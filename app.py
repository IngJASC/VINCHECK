from flask import Flask, jsonify
import requests
import json 
import time

app = Flask(__name__)

# URL BASE de la API NHTSA (usaremos el formato f-string para insertar el VIN)
NHTSA_API_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVin/{vin}?format=json"

# --- CONFIGURACIÓN DE ROBUSTEZ ---
MAX_REINTENTOS = 3  # Máximo número de veces a reintentar la llamada a NHTSA
TIEMPO_BASE_BACKOFF = 1  # Segundo inicial para el backoff (1s, 2s, 4s)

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


@app.route('/api/vehiculo/decodificar/<string:vin>', methods=['GET'])
def decodificar_vin(vin):
    """
    Endpoint principal que recibe un VIN, llama a la API de NHTSA, 
    y devuelve los datos filtrados y ampliados, con reintentos.
    """
    # 1. Validar el VIN (Longitud de 17 caracteres)
    if len(vin) != 17:
        return jsonify({
            "error": "VIN inválido",
            "mensaje": "El VIN debe tener exactamente 17 caracteres."
        }), 400

    # 2. Construir la URL de la NHTSA con el VIN recibido
    url_final = NHTSA_API_URL.format(vin=vin)
    
    datos_nhtsa = None

    # --- Implementación de Reintentos con Backoff Exponencial ---
    for intento in range(MAX_REINTENTOS):
        try:
            # 3. Llamar a la API de la NHTSA
            response = requests.get(url_final, timeout=10) # Añadir timeout
            response.raise_for_status() 
            datos_nhtsa = response.json()
            break  # Éxito, salir del bucle de reintentos
            
        except requests.exceptions.RequestException as e:
            if intento < MAX_REINTENTOS - 1:
                # Calcular el tiempo de espera (1s, 2s, 4s, etc.)
                tiempo_espera = TIEMPO_BASE_BACKOFF * (2 ** intento)
                time.sleep(tiempo_espera)
            else:
                # Último intento fallido
                return jsonify({
                    "error": "Fallo al conectar con la fuente de datos NHTSA",
                    "detalles": f"Fallo después de {MAX_REINTENTOS} intentos. {str(e)}"
                }), 503 # Usar 503 Service Unavailable

    if datos_nhtsa is None:
        # Esto solo debería suceder si el bucle de reintentos falló
        return jsonify({"error": "Error interno del servidor", "mensaje": "No se pudo obtener la respuesta de la NHTSA."}), 500


    # 4. Procesar y Filtrar los datos
    datos_filtrados = procesar_respuesta_nhtsa(datos_nhtsa, vin)

    # 5. Devolver la respuesta limpia
    # Si la respuesta es un diccionario (contiene un error de decodificación), lo devuelve directamente
    if isinstance(datos_filtrados, dict) and datos_filtrados.get("error"):
        return jsonify(datos_filtrados), 400
        
    # Si la respuesta es exitosa (lista), se agrega el VIN en el nivel superior antes de devolver
    respuesta_final = {
        "vin_consultado": vin,
        "datos": datos_filtrados # La matriz de [Identificacion, Auxiliares]
    }

    return jsonify(respuesta_final)


def procesar_respuesta_nhtsa(data_nhtsa, vin_ingresado):
    """
    Filtra la respuesta JSON de la NHTSA, aplica la condicional de "Dato no registrado" 
    y estructura la respuesta como una matriz de dos objetos (Identificación y Auxiliares).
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


    # 2. Inicializar los dos objetos de salida
    identificacion_data = {}
    auxiliares_data = {}
    
    claves_identificacion = ["anio", "marca", "linea", "version"]
    
    resultado_base = {
        nuestra_clave: VALOR_DEFECTO for _, nuestra_clave in CAMPOS_REQUERIDOS.items()
    }
    resultado_base["color"] = "NO DISPONIBLE (Decodificación NHTSA gratuita)"
    
    # 3. Procesar los datos de la NHTSA y poblar resultado_base
    for item in data_nhtsa.get("Results", []):
        variable_name = item.get("Variable")
        value = item.get("Value")
        
        nuestra_clave = CAMPOS_REQUERIDOS.get(variable_name)

        if nuestra_clave and value is not None and value != "":
            # Filtro para limpiar valores como 'None' que a veces devuelve la NHTSA como string
            if value in ("None", "Not Applicable", "N/A", "Unknown"):
                continue # Ignorar y dejar el valor por defecto
                
            valor_procesado = value.strip()
            
            if valor_procesado in ("Yes", "No"):
                resultado_base[nuestra_clave] = "Sí" if valor_procesado == "Yes" else "No"
            elif nuestra_clave == "airbags_ubicacion" and valor_procesado == "None":
                 resultado_base[nuestra_clave] = "No aplica/No registrado"
            
            # --- MEJORA: Normalización de cadenas ---
            elif nuestra_clave in CLAVES_NORMALIZAR:
                resultado_base[nuestra_clave] = valor_procesado.title()
                
            # --- MEJORA: Agregar unidad a la cilindrada ---
            elif nuestra_clave == "cilindrada_L":
                try:
                    # Limitar decimales y agregar ' L'
                    resultado_base[nuestra_clave] = f"{float(valor_procesado):.3f} L"
                except ValueError:
                    resultado_base[nuestra_clave] = valor_procesado
            
            else:
                resultado_base[nuestra_clave] = valor_procesado
    
    
    # 4. Distribuir los datos en los dos objetos de salida y ordenar
    
    id_list = []
    aux_list = []
    
    # a) Manejar Identificación (PRIMER OBJETO)
    for clave in claves_identificacion:
        id_list.append((clave, resultado_base.pop(clave)))
    
    # b) Manejar Auxiliares (SEGUNDO OBJETO)
    # Incluir el color como el primer dato auxiliar
    if 'color' in resultado_base:
        aux_list.append(('color', resultado_base.pop('color')))
        
    # Recorrer el diccionario restante (resultado_base) para separar registrados y no registrados
    
    datos_registrados_restantes = {}
    datos_no_registrados = {}
    
    for clave, valor in resultado_base.items():
        if valor == VALOR_DEFECTO or valor.startswith("NO DISPONIBLE"):
            datos_no_registrados[clave] = valor
        else:
            datos_registrados_restantes[clave] = valor
            
    # Agregar datos registrados restantes al objeto auxiliar (en el orden de CAMPOS_REQUERIDOS)
    for _, nuestra_clave in CAMPOS_REQUERIDOS.items():
        if nuestra_clave in datos_registrados_restantes:
            aux_list.append((nuestra_clave, datos_registrados_restantes.pop(nuestra_clave)))
            
    # Agregar datos NO registrados al final del objeto auxiliar
    for clave, valor in datos_no_registrados.items():
        aux_list.append((clave, valor))

    # Convertir las listas de tuplas a diccionarios
    identificacion_data = dict(id_list)
    auxiliares_data = dict(aux_list)

    # 5. Devolver la matriz de dos objetos
    return [identificacion_data, auxiliares_data]


if __name__ == '__main__':
    # Ejecuta la API en el puerto 5000 (puerto por defecto de Flask)
    # Recomendación: En producción, usar Gunicorn/Waitress y Nginx/Apache.
    app.run(debug=True)
