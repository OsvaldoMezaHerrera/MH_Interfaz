import requests

def obtener_clientes_pppoe(ip_mikrotik, usuario, password):
    url = f"http://{ip_mikrotik}/rest/ppp/active"
    
    # Petición GET a la API REST nativa de RouterOS v7
    respuesta = requests.get(url, auth=(usuario, password), timeout=10)
    
    if respuesta.status_code == 200:
        datos_json = respuesta.json()
        clientes_activos = []
        
        # Filtramos solo la información que nos sirve
        for conexion in datos_json:
            clientes_activos.append({
                "nombre_usuario": conexion.get('name', 'Desconocido'),
                "servicio": conexion.get('service', ''),
                "direccion_ip": conexion.get('address', ''),
                "tiempo_activo": conexion.get('uptime', '')
            })
            
        return clientes_activos
    
    # Si el status code no es 200, devolvemos una lista vacía para no romper el flujo
    return []