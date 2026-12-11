from app.olt_scraper import obtener_datos_olt
from app.state_store import cargar_estado, guardar_estado
from app.telegram_notifier import enviar_alerta_telegram

def tarea_monitoreo(ip_olt, usuario_olt, pass_olt, bot_token, chat_id):
    # 1. Obtener la foto actual de la red
    datos_actuales = obtener_datos_olt(ip_olt, usuario_olt, pass_olt)
    
    # Validamos si hubo un error de conexión con la OLT
    if isinstance(datos_actuales, dict) and "error" in datos_actuales:
        print("Error de conexión con la OLT. Se omite este ciclo.")
        return

    # 2. Cargar la foto anterior
    estado_anterior = cargar_estado()
    nuevo_estado_para_guardar = {}
    
    # 3. Comparar
    for red in datos_actuales:
        id_red = red["id"]
        estado_actual = red["status"]
        descripcion = red["descripcion"]
        
        # Preparamos el nuevo registro para guardarlo al final
        nuevo_estado_para_guardar[id_red] = estado_actual
        
        # Si la red ya existía en el registro anterior, comparamos
        if id_red in estado_anterior:
            estado_viejo = estado_anterior[id_red]
            
            if estado_viejo == "Online" and estado_actual == "Offline":
                mensaje = f"🚨 <b>ALERTA DE CAÍDA</b> 🚨\nRed: {descripcion}\nID: {id_red}\nEstado: Offline"
                enviar_alerta_telegram(bot_token, chat_id, mensaje)
                
            elif estado_viejo == "Offline" and estado_actual == "Online":
                mensaje = f"✅ <b>RECONEXIÓN</b> ✅\nRed: {descripcion}\nID: {id_red}\nEstado: Online"
                enviar_alerta_telegram(bot_token, chat_id, mensaje)
    
    # 4. Sobrescribir el archivo con la foto más reciente
    guardar_estado(nuevo_estado_para_guardar)