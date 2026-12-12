from contextlib import asynccontextmanager
import html
import logging
import os

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import pytz

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
from app.log_buffer import install_memory_log_handler, memory_log_handler  # noqa: E402

install_memory_log_handler()
logger = logging.getLogger("isp_monitor.main")

from app.auth import (  # noqa: E402
    apply_security_headers,
    get_session_from_request,
    is_api_or_fetch_request,
    router as auth_router,
)
from app.backup import ejecutar_respaldo_diario  # noqa: E402
from app.health import evaluate_system_health  # noqa: E402
from app.monitor import tarea_monitoreo  # noqa: E402
from app.sync_service import (  # noqa: E402
    obtener_potencias_cacheadas,
    obtener_redes_sincronizadas,
)
from app.telegram_notifier import enviar_alerta_telegram  # noqa: E402
from app.zones_router import router as zones_router  # noqa: E402
from app.clients_router import router as clients_router  # noqa: E402
from app.finance_router import router as finance_router  # noqa: E402
from app.finance_service import close_month_and_rollover  # noqa: E402
from app.billing_service import current_billing_month, ensure_current_month_payments  # noqa: E402
from app.telegram_worker import procesar_actualizaciones_telegram  # noqa: E402

IP_OLT = os.getenv("OLT_HOST", "192.168.8.200")
USER_OLT = os.getenv("OLT_USER", "admin")
PASS_OLT = os.getenv("OLT_PASSWORD", "")
IP_MIKROTIK = os.getenv("MIKROTIK_HOST", "192.168.8.254")
USER_MK = os.getenv("MIKROTIK_USER", "admin")
PASS_MK = os.getenv("MIKROTIK_PASSWORD", "")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "America/Mexico_City")

try:
    scheduler_tz = pytz.timezone(APP_TIMEZONE)
except Exception:
    logger.warning("Zona horaria '%s' inválida; usando UTC para APScheduler.", APP_TIMEZONE)
    scheduler_tz = pytz.UTC

scheduler = BackgroundScheduler(timezone=scheduler_tz)


@asynccontextmanager
async def lifespan(application: FastAPI):
    logger.info("Iniciando plataforma INTERNET MH...")
    mensaje_inicio = (
        "🤖 <b>Monitor INTERNET MH Iniciado</b>\n"
        "El sistema está en línea y vigilando OLT, MikroTik y Supabase."
    )
    enviar_alerta_telegram(BOT_TOKEN, CHAT_ID, mensaje_inicio)

    scheduler.add_job(
        tarea_monitoreo,
        "interval",
        minutes=5,
        args=[IP_OLT, USER_OLT, PASS_OLT, BOT_TOKEN, CHAT_ID],
        id="monitoreo_olt",
        replace_existing=True,
    )
    scheduler.add_job(
        evaluate_system_health,
        "interval",
        minutes=5,
        id="diagnostico_salud",
        replace_existing=True,
    )
    scheduler.add_job(
        ejecutar_respaldo_diario,
        "cron",
        hour=3,
        minute=0,
        args=[BOT_TOKEN, CHAT_ID],
        id="respaldo_diario_03am",
        replace_existing=True,
    )
    scheduler.add_job(
        procesar_actualizaciones_telegram,
        "interval",
        seconds=10,
        id="telegram_callbacks",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        lambda: ensure_current_month_payments(current_billing_month()),
        "cron",
        day=1,
        hour=0,
        minute=1,
        id="generar_pagos_mes",
        replace_existing=True,
    )
    scheduler.add_job(
        lambda: ensure_current_month_payments(current_billing_month()),
        "date",
        id="generar_pagos_inicio",
        replace_existing=True,
    )
    scheduler.add_job(
        close_month_and_rollover,
        "cron",
        day=1,
        hour=0,
        minute=5,
        id="cierre_mensual",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("APScheduler iniciado (monitoreo 5m, salud 5m, respaldo diario 03:00).")

    try:
        yield
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)
            logger.info("APScheduler detenido correctamente.")


app = FastAPI(title="INTERNET MH — Monitor & Gestión", lifespan=lifespan)

if os.path.exists("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(auth_router)
app.include_router(zones_router)
app.include_router(clients_router)
app.include_router(finance_router)

_PUBLIC_EXACT_PATHS = frozenset({"/login", "/logout"})


@app.middleware("http")
async def protect_routes_middleware(request: Request, call_next):
    path = request.url.path
    if path in _PUBLIC_EXACT_PATHS or path.startswith("/static/"):
        response = await call_next(request)
        return apply_security_headers(response)

    session = get_session_from_request(request)
    if session is None:
        if is_api_or_fetch_request(request):
            response = JSONResponse(
                status_code=401,
                content={"detail": "Sesión requerida o expirada. Inicia sesión en /login."},
            )
        else:
            response = RedirectResponse(url="/login", status_code=303)
        return apply_security_headers(response)

    request.state.session = session
    response = await call_next(request)
    return apply_security_headers(response)


@app.get("/", response_class=HTMLResponse)
def cargar_interfaz(request: Request):
    session = getattr(request.state, "session", None) or {}
    operador = str(session.get("operator") or "Desconocido")

    if os.path.exists("templates/dashboard.html"):
        with open("templates/dashboard.html", "r", encoding="utf-8") as archivo_html:
            contenido = archivo_html.read()
        contenido = contenido.replace("{{OPERATOR_NAME}}", html.escape(operador))
        return HTMLResponse(content=contenido, status_code=200)
    return HTMLResponse(content="<h1>Error: Archivo de interfaz no encontrado</h1>", status_code=404)


@app.get("/clients", response_class=HTMLResponse)
def cargar_clientes(request: Request):
    session = getattr(request.state, "session", None) or {}
    operador = str(session.get("operator") or "Desconocido")
    if os.path.exists("templates/clients.html"):
        with open("templates/clients.html", "r", encoding="utf-8") as f:
            contenido = f.read()
        contenido = contenido.replace("{{OPERATOR_NAME}}", html.escape(operador))
        return HTMLResponse(content=contenido, status_code=200)
    return HTMLResponse(content="<h1>Error: Archivo de interfaz no encontrado</h1>", status_code=404)


@app.get("/finance", response_class=HTMLResponse)
def cargar_finanzas(request: Request):
    session = getattr(request.state, "session", None) or {}
    operador = str(session.get("operator") or "Desconocido")
    if os.path.exists("templates/finance.html"):
        with open("templates/finance.html", "r", encoding="utf-8") as f:
            contenido = f.read()
        contenido = contenido.replace("{{OPERATOR_NAME}}", html.escape(operador))
        return HTMLResponse(content=contenido, status_code=200)
    return HTMLResponse(content="<h1>Error: Archivo de interfaz no encontrado</h1>", status_code=404)


@app.get("/api/health")
def obtener_salud_sistema():
    return evaluate_system_health()


@app.get("/api/logs")
def obtener_logs_recientes(limit: int = 50):
    safe_limit = max(1, min(limit, 200))
    return {"ok": True, "lines": memory_log_handler.tail(safe_limit)}


@app.get("/api/redes")
def obtener_estado_general(force: bool = False):
    resultado = obtener_redes_sincronizadas(
        ip_olt=IP_OLT,
        user_olt=USER_OLT,
        pass_olt=PASS_OLT,
        ip_mk=IP_MIKROTIK,
        user_mk=USER_MK,
        pass_mk=PASS_MK,
        force_refresh=force,
    )
    if not resultado.get("ok"):
        return JSONResponse(
            status_code=int(resultado.get("status_code", 500)),
            content={"mensaje": resultado.get("mensaje", "Error al consultar la OLT")},
        )
    return {
        "datos": resultado.get("datos", []),
        "olt_warning": resultado.get("olt_warning"),
    }


@app.get("/api/potencias")
def obtener_potencias(force: bool = False):
    potencias = obtener_potencias_cacheadas(
        ip_olt=IP_OLT,
        user_olt=USER_OLT,
        pass_olt=PASS_OLT,
        force_refresh=force,
    )
    return {"datos": potencias}
