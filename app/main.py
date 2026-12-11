import os
from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from apscheduler.schedulers.background import BackgroundScheduler
from app.monitor import tarea_monitoreo
from app.olt_scraper import obtener_datos_olt, obtener_potencias_olt
from app.mikrotik_client import obtener_clientes_pppoe
from app.telegram_notifier import enviar_alerta_telegram # 1. AGREGAMOS ESTE IMPORT
import os
import re

app = FastAPI()

# Tus tokens reales
IP_OLT = os.getenv("OLT_HOST", "192.168.8.200")
USER_OLT = os.getenv("OLT_USER", "admin")
PASS_OLT = os.getenv("OLT_PASSWORD", "")
IP_MIKROTIK = os.getenv("MIKROTIK_HOST", "192.168.8.254")
USER_MK = os.getenv("MIKROTIK_USER", "admin")
PASS_MK = os.getenv("MIKROTIK_PASSWORD", "")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

if os.path.exists("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

scheduler = BackgroundScheduler()

@app.on_event("startup")
def iniciar_servidor():
    # 2. AGREGAMOS EL MENSAJE DE SALUDO INMEDIATO
    mensaje_inicio = "🤖 <b>Monitor MH Solutions Iniciado</b>\nEl sistema está en línea y vigilando las redes."
    enviar_alerta_telegram(BOT_TOKEN, CHAT_ID, mensaje_inicio)
    
    scheduler.add_job(tarea_monitoreo, 'interval', minutes=5, args=[IP_OLT, USER_OLT, PASS_OLT, BOT_TOKEN, CHAT_ID])
    scheduler.start()

@app.get("/", response_class=HTMLResponse)
def cargar_interfaz():
    if os.path.exists("templates/dashboard.html"):
        with open("templates/dashboard.html", "r", encoding="utf-8") as archivo_html:
            return HTMLResponse(content=archivo_html.read(), status_code=200)
    return HTMLResponse(content="<h1>Error: Archivo de interfaz no encontrado</h1>", status_code=404)

# FASE 1: Carga la lista base rápido
@app.get("/api/redes")
def obtener_estado_general():
    datos_olt = obtener_datos_olt(IP_OLT, USER_OLT, PASS_OLT)
    datos_mk = obtener_clientes_pppoe(IP_MIKROTIK, USER_MK, PASS_MK)
    
    if isinstance(datos_olt, dict) and "error" in datos_olt:
        return JSONResponse(status_code=500, content={"mensaje": datos_olt["error"]})
        
    resultado_final = []
    mk_usados = [] 
    
    for red in datos_olt:
        match_olt = re.match(r'^(\d+)[-_]', red["descripcion"])
        num_olt = int(match_olt.group(1)) if match_olt else 99999
        
        uptime_mk = "-"
        nombre_pppoe = "Desconocido"
        
        for i, cliente in enumerate(datos_mk):
            match_mk = re.search(r'\d+', cliente["nombre_usuario"])
            num_mk = int(match_mk.group()) if match_mk else -1
            
            if num_olt != 99999 and num_olt == num_mk:
                uptime_mk = cliente["tiempo_activo"]
                nombre_pppoe = cliente["nombre_usuario"]
                mk_usados.append(i)
                break 
                
        resultado_final.append({
            "id": red["id"],
            "status": red["status"],
            "descripcion": red["descripcion"],
            "rx_power_onu": red["rx_power_onu"],
            "cliente_pppoe": nombre_pppoe,
            "tiempo_activo": uptime_mk
        })
        
    for i, cliente in enumerate(datos_mk):
        if i not in mk_usados:
            resultado_final.append({
                "id": "NO EN OLT",
                "status": "Fantasma",
                "descripcion": "Revisar en MikroTik",
                "rx_power_onu": "-",
                "cliente_pppoe": cliente["nombre_usuario"],
                "tiempo_activo": cliente["tiempo_activo"]
            })
            
    return {"datos": resultado_final}

# FASE 2: Ruta nueva para que el frontend pida las potencias
@app.get("/api/potencias")
def obtener_potencias():
    potencias = obtener_potencias_olt(IP_OLT, USER_OLT, PASS_OLT)
    return {"datos": potencias}