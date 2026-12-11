import json
import os

RUTA_ARCHIVO = "data/last_state.json"

def cargar_estado():
    # Verificamos si el archivo existe antes de intentar abrirlo
    if os.path.exists(RUTA_ARCHIVO):
        with open(RUTA_ARCHIVO, 'r') as archivo:
            contenido = archivo.read()
            # Validamos que el archivo no esté vacío
            if contenido:
                return json.loads(contenido)
    # Si no existe o está vacío, retornamos un diccionario en blanco
    return {}

def guardar_estado(estado_actual):
    # Verificamos si la carpeta 'data' existe, si no, la creamos
    directorio = os.path.dirname(RUTA_ARCHIVO)
    if not os.path.exists(directorio):
        os.makedirs(directorio)
        
    with open(RUTA_ARCHIVO, 'w') as archivo:
        json.dump(estado_actual, archivo)