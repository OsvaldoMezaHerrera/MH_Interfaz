from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import html
import logging
import os
import threading
import time
from typing import Any, Optional

import requests
import urllib3

from app.supabase_client import check_supabase_health
from app.telegram_notifier import enviar_alerta_telegram

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger("isp_monitor.health")

_health_lock = threading.Lock()
_previous_statuses: dict[str, Optional[str]] = {
    "supabase": None,
    "olt": None,
    "mikrotik": None,
}

_SERVICE_NAMES = {
    "supabase": "Supabase BD",
    "olt": "OLT GPON",
    "mikrotik": "MikroTik RouterOS",
}


def _describe_network_error(exc: Exception, host: str) -> str:
    text = str(exc)
    lower = text.lower()
    if isinstance(exc, requests.exceptions.Timeout) or "timed out" in lower:
        return f"Timeout ({host} sin respuesta)"
    if "connection refused" in lower:
        return f"Conexión rechazada ({host})"
    if "no route to host" in lower or "network is unreachable" in lower or "host is unreachable" in lower:
        return f"Host inalcanzable ({host})"
    if "name or service not known" in lower or "temporary failure in name resolution" in lower:
        return f"Error DNS ({host})"
    return f"Sin conexión con {host} ({exc.__class__.__name__})"


def check_olt_health(ip_olt: Optional[str] = None, timeout_sec: float = 4.0) -> dict[str, Any]:
    """
    Verifica comunicación HTTPS directa con la OLT sin invalidar sesiones activas de scraping.
    """
    host = (ip_olt if ip_olt is not None else os.getenv("OLT_HOST", "192.168.8.200")).strip()
    start = time.perf_counter()

    if not host:
        return {
            "label": "OLT",
            "host": "",
            "status": "ERROR",
            "latency_ms": 0.0,
            "detail": "OLT_HOST no configurado en .env",
        }

    try:
        resp = requests.get(
            f"https://{host}/",
            verify=False,
            timeout=timeout_sec,
            allow_redirects=True,
        )
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        if resp.status_code < 500:
            return {
                "label": "OLT",
                "host": host,
                "status": "OK",
                "latency_ms": latency_ms,
                "detail": "OK",
            }
        detail = f"HTTP {resp.status_code} en {host}"
        logger.warning("Healthcheck OLT con error HTTP | host=%s status=%s", host, resp.status_code)
        return {
            "label": "OLT",
            "host": host,
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": detail,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        detail = _describe_network_error(exc, host)
        logger.error("Healthcheck OLT falló | host=%s latency_ms=%s detail=%s", host, latency_ms, detail)
        return {
            "label": "OLT",
            "host": host,
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": detail,
        }


def check_mikrotik_health(
    ip_mikrotik: Optional[str] = None,
    usuario: Optional[str] = None,
    password: Optional[str] = None,
    timeout_sec: float = 4.0,
) -> dict[str, Any]:
    """Verifica comunicación y autenticación REST API con MikroTik RouterOS v7."""
    host = (ip_mikrotik if ip_mikrotik is not None else os.getenv("MIKROTIK_HOST", "192.168.8.254")).strip()
    user = (usuario if usuario is not None else os.getenv("MIKROTIK_USER", "admin")).strip()
    pwd = password if password is not None else os.getenv("MIKROTIK_PASSWORD", "")
    start = time.perf_counter()

    if not host:
        return {
            "label": "MikroTik",
            "host": "",
            "status": "ERROR",
            "latency_ms": 0.0,
            "detail": "MIKROTIK_HOST no configurado en .env",
        }

    try:
        resp = requests.get(
            f"http://{host}/rest/system/identity",
            auth=(user, pwd),
            timeout=timeout_sec,
        )
        if resp.status_code == 403:
            resp = requests.get(
                f"http://{host}/rest/ppp/active?.proplist=.id",
                auth=(user, pwd),
                timeout=timeout_sec,
            )

        latency_ms = round((time.perf_counter() - start) * 1000, 1)

        if resp.status_code == 200:
            return {
                "label": "MikroTik",
                "host": host,
                "status": "OK",
                "latency_ms": latency_ms,
                "detail": "OK",
            }
        if resp.status_code == 401:
            detail = f"Credenciales rechazadas (HTTP 401 en {host})"
        else:
            detail = f"HTTP {resp.status_code} en {host}"

        logger.warning("Healthcheck MikroTik con error | host=%s detail=%s", host, detail)
        return {
            "label": "MikroTik",
            "host": host,
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": detail,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        detail = _describe_network_error(exc, host)
        logger.error(
            "Healthcheck MikroTik falló | host=%s latency_ms=%s detail=%s",
            host,
            latency_ms,
            detail,
        )
        return {
            "label": "MikroTik",
            "host": host,
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": detail,
        }


def _notify_transitions(services: dict[str, dict[str, Any]]) -> None:
    """Detecta transiciones de OK -> ERROR y envía alerta inmediata por Telegram."""
    transitions_to_alert: list[tuple[str, dict[str, Any]]] = []

    with _health_lock:
        for key, info in services.items():
            current = info.get("status")
            previous = _previous_statuses.get(key)
            if previous == "OK" and current == "ERROR":
                transitions_to_alert.append((key, info))
            _previous_statuses[key] = current

    if not transitions_to_alert:
        return

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

    for key, info in transitions_to_alert:
        service_title = _SERVICE_NAMES.get(key, key.upper())
        host = info.get("host")
        host_line = f"🌐 <b>Host:</b> <code>{html.escape(str(host))}</code>\n" if host else ""
        mensaje = (
            "🚨 <b>ALERTA DE SALUD — SERVICIO CAÍDO</b> 🚨\n"
            f"🔧 <b>Componente:</b> {html.escape(service_title)}\n"
            f"{host_line}"
            f"⏱️ <b>Latencia:</b> {info.get('latency_ms', 0)} ms\n"
            f"❌ <b>Diagnóstico:</b> <code>{html.escape(str(info.get('detail', 'Error')))}</code>"
        )
        logger.warning(
            "Transición OK -> ERROR detectada | component=%s detail=%s",
            key,
            info.get("detail"),
        )
        enviar_alerta_telegram(bot_token, chat_id, mensaje)


def evaluate_system_health() -> dict[str, Any]:
    """
    Ejecuta en paralelo la verificación de Supabase BD, OLT y MikroTik.
    Nunca lanza excepciones.
    """
    with ThreadPoolExecutor(max_workers=3) as executor:
        fut_db = executor.submit(check_supabase_health)
        fut_olt = executor.submit(check_olt_health)
        fut_mk = executor.submit(check_mikrotik_health)

        try:
            db_res = fut_db.result()
        except Exception as exc:
            logger.error("Excepción inesperada en check_supabase_health: %s", exc)
            db_res = {"status": "ERROR", "latency_ms": 0.0, "detail": str(exc)}

        try:
            olt_res = fut_olt.result()
        except Exception as exc:
            logger.error("Excepción inesperada en check_olt_health: %s", exc)
            olt_res = {"label": "OLT", "status": "ERROR", "latency_ms": 0.0, "detail": str(exc)}

        try:
            mk_res = fut_mk.result()
        except Exception as exc:
            logger.error("Excepción inesperada en check_mikrotik_health: %s", exc)
            mk_res = {"label": "MikroTik", "status": "ERROR", "latency_ms": 0.0, "detail": str(exc)}

    db_info = {
        "label": "BD",
        "status": db_res.get("status", "ERROR"),
        "latency_ms": db_res.get("latency_ms", 0.0),
        "detail": db_res.get("detail", "Error desconocido"),
    }

    services = {
        "supabase": db_info,
        "olt": olt_res,
        "mikrotik": mk_res,
    }

    _notify_transitions(services)

    all_ok = all(item.get("status") == "OK" for item in services.values())
    return {
        "overall": "OK" if all_ok else "DEGRADED",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "services": services,
    }
