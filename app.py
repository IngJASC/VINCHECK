from flask import Flask, jsonify, request
import requests
import json 
import time
import os
import re # Necesario para la detección de VIN por RegEx

app = Flask(__name__)

# URL BASE de la API NHTSA (usaremos el formato f-string para insertar el VIN)
NHTSA_API_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVin/{vin}?format=json"

# EXPRESIÓN REGULAR para un VIN (17 caracteres, excluye I, O, Q)
VIN_REGEX = r'\b[A-HJ-NPR-Z0-9]{17}\b'

# --- CONFIGURACIÓN DE ROBUSTEZ ---
MAX_REINTENTOS = 3  
TIEMPO_BASE_BACKOFF = 1  

# Definición de los campos que queremos extraer, mapeados a las claves que usaremos en nuestra API.
CAMPOS_REQUERIDOS = {
    # 1. Datos Esenciales (Irán en el PRIMER objeto JSON)
    "Model Year": "anio", 
    "Make": "marca",
    "Model": "linea",
    "Series": "version",
    # 2. Datos Generales y de Fabricación (Auxiliares - Irán en el SEGUNDO objeto JSON)
    "Body Class": "tipo_carroceria",
    "Doors": "num_puertas",
    "Plant Country": "pais_fabricacion",
    # 3. Datos del Motor
    "Engine Number of Cylinders": "cilindros",
    "Displacement (L)": "cilindrada_L",
    "Fuel Type - Primary": "tipo_combustible",
    # 4. Datos de Transmisión/Rendimiento
    "Drive Type": "tipo_traccion",
    "Transmission Style": "transmision_estilo",
    "Transmission Speeds": "transmision_velocidades",
    # 5. Datos de Seguridad
    "Anti-lock Braking System (ABS)": "abs_disponible",
    "Electronic Stability Control (ESC)": "esc_disponible",
    "Air Bag Locations": "airbags_ubicacion"
}

# Valor por defecto si el dato está ausente
VALOR_DEFECTO = "Dato no registrado"

# Lista de claves que deberían normalizarse a Título de Caso (Title Case)
CLAVES_NORMALIZAR = ["marca", "linea", "version", "tipo_carroceria", "pais_fabricacion", "tipo_combustible"]

# --- FUNCIÓN AUXILIAR DE LLAMADA HTTP ---

def llamar_api(url, intentos):
    """Función unificada para llamadas a NHTSA con reintentos."""
    for intento in range(intentos):
        try:
            response = requests.get(url, timeout=10) # Añadir timeout
            response.raise_for_status() 
            return response.json()
        except requests.exceptions.RequestException as e:
            if intento < MAX_REINTENTOS - 1:
                tiempo_espera = TIEMPO_BASE_BACKOFF * (2 ** intento)
                time.sleep(tiempo_espera)
            else:
                raise e
    return None

# --- FUNCIÓN DE PROCESAMIENTO CENTRAL ---

def procesar_respuesta_nhtsa(data_nhtsa, vin_ingresado):
    """
    Filtra la respuesta JSON de la NHTSA, aplica la condicional de "Dato no registrado" 
    y estructura la respuesta como una matriz de dos objetos.
    """
    
    # 1. Verificar si la decodificación fue limpia (Error Code 0)
    error_code = next((item.get("Value") for item in data_nhtsa.get("Results", []) if item.get("Variable") == "Error Code"), None)
    
    if error_code != '0':
        # Si la decodificación no fue limpia, devolver un error de negocio
        mensaje_error = next((item.get("Value") for item in data_nhtsa.get("Results", []) if item.get("Variable") == "Error Text"), "VIN no decodificable por NHTSA.")
        return {
            "error": "VIN_NO_DECODIFICABLE",
            "vin_consultado": vin_ingresado,
            "mensaje": mensaje_error,
            "detalles_nhtsa": data_nhtsa.get("Results")
        }


    # 2. Inicializar el resultado y poblar
    resultado_filtrado = {
        nuestra_clave: VALOR_DEFECTO for _, nuestra_clave in CAMPOS_REQUERIDOS.items()
    }
    resultado_filtrado["color"] = "NO DISPONIBLE (Decodificación NHTSA gratuita)"
    
    for item in data_nhtsa.get("Results", []):
        variable_name = item.get("Variable")
        value = item.get("Value")
        
        nuestra_clave = CAMPOS_REQUERIDOS.get(variable_name)

        if nuestra_clave and value is not None and value != "":
            # Filtro para limpiar valores que la NHTSA usa para indicar ausencia
            if value.strip() in ("None", "Not Applicable", "N/A", "Unknown"):
                continue 
                
            valor_procesado = value.strip()
            
            # Lógica de limpieza y normalización
            if valor_procesado in ("Yes", "No"):
                resultado_filtrado[nuestra_clave] = "Sí" if valor_procesado == "Yes" else "No"
            elif nuestra_clave == "airbags_ubicacion" and valor_procesado == "None":
                 resultado_filtrado[nuestra_clave] = "No aplica/No registrado"
            elif nuestra_clave in CLAVES_NORMALIZAR:
                resultado_filtrado[nuestra_clave] = valor_procesado.title()
            elif nuestra_clave == "cilindrada_L":
                try:
                    resultado_filtrado[nuestra_clave] = f"{float(valor_procesado):.3f} L"
                except ValueError:
                    resultado_filtrado[nuestra_clave] = valor_procesado
            else:
                resultado_filtrado[nuestra_clave] = valor_procesado
    
    
    # 3. Estructurar y Ordenar la Salida
    claves_identificacion = ["anio", "marca", "linea", "version"]
    identificacion_data = {}
    auxiliares_data = {}
    
    # Separación de identificación y auxiliares
    for clave in claves_identificacion:
        if clave in resultado_filtrado:
            identificacion_data[clave] = resultado_filtrado.pop(clave)

    if 'color' in resultado_filtrado:
        auxiliares_data['color'] = resultado_filtrado.pop('color')

    # Separar el resto de registrados y no registrados
    datos_registrados_restantes = {}
    datos_no_registrados = {}
    for clave, valor in resultado_filtrado.items():
        if valor == VALOR_DEFECTO or valor.startswith("NO DISPONIBLE"):
            datos_no_registrados[clave] = valor
        else:
            datos_registrados_restantes[clave] = valor
    
    # Poner el resto de datos registrados y luego los no registrados en auxiliares_data
    for _, nuestra_clave in CAMPOS_REQUERIDOS.items():
        if nuestra_clave in datos_registrados_restantes:
            auxiliares_data[nuestra_clave] = datos_registrados_restantes.pop(nuestra_clave)
    
    for clave, valor in datos_no_registrados.items():
        auxiliares_data[clave] = valor

    return [identificacion_data, auxiliares_data]


# --- LÓGICA DE DECODIFICACIÓN Y ENDPOINTS ---

# La lógica central de decodificación (sin failover a APIs de pago)
def decodificar_vin_logic(vin):
    """Lógica principal de decodificación de NHTSA."""
    url_final = NHTSA_API_URL.format(vin=vin)
    
    try:
        datos_nhtsa = llamar_api(url_final, MAX_REINTENTOS)
    except requests.exceptions.RequestException as e:
        return jsonify({
            "error": "Fallo al conectar con la fuente de datos NHTSA",
            "detalles": str(e)
        }), 503

    if datos_nhtsa is None:
        return jsonify({"error": "Error interno del servidor", "mensaje": "No se pudo obtener la respuesta de la NHTSA."}), 500

    datos_filtrados = procesar_respuesta_nhtsa(datos_nhtsa, vin)

    if isinstance(datos_filtrados, dict) and datos_filtrados.get("error"):
        # Error de negocio (VIN no decodificable por NHTSA)
        return jsonify(datos_filtrados), 400
        
    respuesta_final = {
        "vin_consultado": vin,
        "datos": datos_filtrados # La matriz de [Identificacion, Auxiliares]
    }

    return jsonify(respuesta_final)

# ENDPOINT 1: Decodificación por VIN (GET)
@app.route('/api/vehiculo/decodificar/<string:vin>', methods=['GET'])
def decodificar_vin(vin):
    if len(vin) != 17:
        return jsonify({"error": "VIN inválido", "mensaje": "El VIN debe tener exactamente 17 caracteres."}), 400
    return decodificar_vin_logic(vin)

# ENDPOINT 2: Detección y Decodificación por Texto (POST)
@app.route('/api/vehiculo/detectar-y-decodificar', methods=['POST'])
def detectar_y_decodificar():
    """
    Recibe una descripción de texto, extrae el VIN usando Regex y luego lo decodifica.
    """
    try:
        data = request.get_json()
        texto = data.get('texto', '')
    except Exception:
        return jsonify({"error": "FORMATO_JSON_INVALIDO", "mensaje": "Se espera un JSON con la clave 'texto'."}), 400

    if not texto or not isinstance(texto, str):
        return jsonify({"error": "TEXTO_REQUERIDO", "mensaje": "El cuerpo de la solicitud debe contener texto para analizar."}), 400

    match = re.search(VIN_REGEX, texto.upper())

    if not match:
        return jsonify({
            "error": "VIN_NO_ENCONTRADO",
            "mensaje": "No se encontró ningún patrón VIN válido de 17 caracteres en el texto proporcionado."
        }), 400

    vin_extraido = match.group(0)
    
    return decodificar_vin_logic(vin_extraido)


if __name__ == '__main__':
    # Render usa la variable de entorno PORT para asignar un puerto dinámico.
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
