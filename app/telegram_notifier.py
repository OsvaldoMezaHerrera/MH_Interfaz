import requests

def enviar_alerta_telegram(bot_token, chat_id, mensaje):
    url_api = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    
    parametros = {
        "chat_id": chat_id,
        "text": mensaje,
        "parse_mode": "HTML" # Permite usar negritas (<b>) en el mensaje
    }
    
    respuesta = requests.post(url_api, json=parametros, timeout=10)
    
    # Validamos si el mensaje fue entregado correctamente
    if respuesta.status_code == 200:
        return True
    
    return False