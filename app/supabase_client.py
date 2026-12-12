import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from dotenv import load_dotenv
from postgrest import SyncPostgrestClient
from supabase import Client, create_client
from supabase.lib.client_options import SyncClientOptions

load_dotenv()

logger = logging.getLogger("isp_monitor.supabase")

SOFT_DELETE_TABLES = frozenset({"zones", "subscribers", "expenses"})
TABLES_WITH_UPDATED_AT = frozenset({"subscribers", "monthly_payments"})
ALLOWED_RELATIONS = frozenset(
    {
        "zones",
        "subscribers",
        "monthly_payments",
        "expenses",
        "monthly_closures",
        "audit_logs",
        "v_subscriber_debt_summary",
    }
)

_PLACEHOLDER_MARKERS = (
    "tu-proyecto.supabase.co",
    "tu_service_role_key",
    "cambia_esto",
)

_JWT_KEY_PATTERN = re.compile(r"^[A-Za-z0-9-_=]+\.[A-Za-z0-9-_=]+\.?[A-Za-z0-9-_.+/=]*$")
_client_lock = threading.Lock()
_supabase_client: Optional[Client | SyncPostgrestClient] = None
_cached_credentials: tuple[str, str] = ("", "")


def _read_supabase_credentials() -> tuple[str, str, Optional[str]]:
    """Lee y valida las credenciales de Supabase desde variables de entorno."""
    url = (os.getenv("SUPABASE_URL") or "").strip()
    key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()

    if not url or not key:
        return "", "", "SUPABASE_URL o SUPABASE_SERVICE_ROLE_KEY no configuradas en .env"

    if any(marker in url or marker in key for marker in _PLACEHOLDER_MARKERS):
        return "", "", "Credenciales de Supabase con valores de ejemplo en .env"

    if not (url.startswith("https://") or url.startswith("http://")):
        return "", "", "SUPABASE_URL inválida (debe iniciar con https://)"

    return url, key, None


def _summarize_exception(exc: Exception) -> str:
    """Resume una excepción de red o PostgREST sin exponer secretos."""
    msg = str(exc).strip() or exc.__class__.__name__
    lower = msg.lower()
    if "timed out" in lower or "timeout" in lower:
        return "Timeout al conectar con Supabase"
    if "name or service not known" in lower or "temporary failure in name resolution" in lower:
        return "Sin resolución DNS / sin salida a Internet"
    if "network is unreachable" in lower or "connecterror" in lower or "connection refused" in lower:
        return "Sin conexión de red hacia Supabase"
    if "invalid api key" in lower or "jwt" in lower or "401" in lower:
        return "SUPABASE_SERVICE_ROLE_KEY rechazada (401)"
    if len(msg) > 140:
        return f"{msg[:137]}..."
    return msg


def get_supabase_client() -> Optional[Client | SyncPostgrestClient]:
    """
    Devuelve una instancia reutilizable del cliente Supabase / PostgREST.
    Soporta tanto llaves service_role JWT clásicas (eyJ...) como llaves secretas modernas (sb_secret_...).
    Nunca lanza excepciones: ante falta de red o configuración devuelve None.
    """
    global _supabase_client, _cached_credentials

    url, key, config_error = _read_supabase_credentials()
    if config_error:
        logger.warning("Supabase no inicializado: %s", config_error)
        return None

    with _client_lock:
        if _supabase_client is not None and _cached_credentials == (url, key):
            return _supabase_client

        try:
            if _JWT_KEY_PATTERN.match(key):
                options = SyncClientOptions(
                    auto_refresh_token=False,
                    persist_session=False,
                    postgrest_client_timeout=8,
                )
                _supabase_client = create_client(url, key, options=options)
            else:
                rest_url = f"{url.rstrip('/')}/rest/v1"
                headers = {
                    "apikey": key,
                    "Authorization": f"Bearer {key}",
                }
                _supabase_client = SyncPostgrestClient(
                    rest_url,
                    headers=headers,
                    schema="public",
                    timeout=8,
                )
            _cached_credentials = (url, key)
            logger.info("Cliente Supabase inicializado correctamente")
            return _supabase_client
        except Exception as exc:
            _supabase_client = None
            logger.error(
                "Fallo al inicializar cliente Supabase | error_type=%s detail=%s",
                exc.__class__.__name__,
                _summarize_exception(exc),
            )
            return None


def check_supabase_health() -> dict[str, Any]:
    """
    Ejecuta una consulta ligera a la tabla 'zones' midiendo latencia en ms.
    Jamás lanza excepciones para no afectar FastAPI, OLT ni MikroTik.
    """
    start = time.perf_counter()
    _, _, config_error = _read_supabase_credentials()
    if config_error:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        return {
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": config_error,
        }

    client = get_supabase_client()
    if client is None:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        return {
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": "No se pudo inicializar el cliente Supabase",
        }

    try:
        client.table("zones").select("id").limit(1).execute()
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        return {
            "status": "OK",
            "latency_ms": latency_ms,
            "detail": "OK",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        detail = _summarize_exception(exc)
        logger.error(
            "Healthcheck Supabase falló | latency_ms=%s error_type=%s detail=%s",
            latency_ms,
            exc.__class__.__name__,
            detail,
        )
        return {
            "status": "ERROR",
            "latency_ms": latency_ms,
            "detail": detail,
        }


def select_records(
    table: str,
    columns: str = "*",
    filters: Optional[dict[str, Any]] = None,
    include_deleted: bool = False,
    order_by: Optional[str] = None,
    ascending: bool = True,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    """Consulta segura sobre Supabase con filtro automático de soft-delete."""
    if table not in ALLOWED_RELATIONS:
        msg = f"Tabla o vista no permitida: {table}"
        logger.error("select_records rechazado | table=%s", table)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    try:
        query = client.table(table).select(columns)
        if table in SOFT_DELETE_TABLES and not include_deleted:
            query = query.is_("deleted_at", "null")

        if filters:
            for col, val in filters.items():
                if val is None:
                    query = query.is_(col, "null")
                else:
                    query = query.eq(col, val)

        if order_by:
            query = query.order(order_by, desc=not ascending)

        if limit is not None:
            query = query.limit(limit)

        response = query.execute()
        rows = response.data if response and response.data is not None else []
        return {"ok": True, "data": rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en select_records | table=%s error_type=%s detail=%s",
            table,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}


def fetch_all_table_rows(table: str, page_size: int = 1000) -> dict[str, Any]:
    """
    Exporta todas las filas de una tabla paginando por bloques (incluyendo registros con deleted_at)
    para respaldos completos. Envuelto en try/except.
    """
    if table not in ALLOWED_RELATIONS:
        msg = f"Tabla no permitida para exportación: {table}"
        logger.error("fetch_all_table_rows rechazado | table=%s", table)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    all_rows: list[dict[str, Any]] = []
    offset = 0
    try:
        while True:
            response = (
                client.table(table)
                .select("*")
                .range(offset, offset + page_size - 1)
                .execute()
            )
            batch = response.data if response and response.data is not None else []
            all_rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size

        return {"ok": True, "data": all_rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en fetch_all_table_rows | table=%s offset=%s error_type=%s detail=%s",
            table,
            offset,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}


def insert_record(table: str, payload: dict[str, Any] | list[dict[str, Any]]) -> dict[str, Any]:
    """Inserta uno o varios registros de forma segura sin interrumpir el servicio ante fallos."""
    if table not in ALLOWED_RELATIONS or table == "v_subscriber_debt_summary":
        msg = f"Inserción no permitida en: {table}"
        logger.error("insert_record rechazado | table=%s", table)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    try:
        response = client.table(table).insert(payload).execute()
        rows = response.data if response and response.data is not None else []
        logger.info("Registro insertado en Supabase | table=%s count=%d", table, len(rows))
        return {"ok": True, "data": rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en insert_record | table=%s error_type=%s detail=%s",
            table,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}


def upsert_ignore_duplicates(
    table: str,
    payload: dict[str, Any] | list[dict[str, Any]],
    on_conflict: str,
) -> dict[str, Any]:
    """
    Inserta registros nuevos usando ON CONFLICT DO NOTHING (ignore_duplicates=True),
    garantizando que jamás se sobrescriban filas existentes durante sincronizaciones.
    """
    if table not in ALLOWED_RELATIONS or table == "v_subscriber_debt_summary":
        msg = f"Upsert no permitido en: {table}"
        logger.error("upsert_ignore_duplicates rechazado | table=%s", table)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    try:
        response = (
            client.table(table)
            .upsert(payload, on_conflict=on_conflict, ignore_duplicates=True)
            .execute()
        )
        rows = response.data if response and response.data is not None else []
        logger.info(
            "Upsert sin sobrescritura en Supabase | table=%s on_conflict=%s inserted=%d",
            table,
            on_conflict,
            len(rows),
        )
        return {"ok": True, "data": rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en upsert_ignore_duplicates | table=%s error_type=%s detail=%s",
            table,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}


def update_record(
    table: str,
    record_id: Any,
    payload: dict[str, Any],
    id_column: str = "id",
) -> dict[str, Any]:
    """Actualiza un registro por su identificador de forma segura."""
    if table not in ALLOWED_RELATIONS or table == "v_subscriber_debt_summary":
        msg = f"Actualización no permitida en: {table}"
        logger.error("update_record rechazado | table=%s", table)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    safe_payload = dict(payload)
    if table in TABLES_WITH_UPDATED_AT and "updated_at" not in safe_payload:
        safe_payload["updated_at"] = datetime.now(timezone.utc).isoformat()

    try:
        response = (
            client.table(table)
            .update(safe_payload)
            .eq(id_column, record_id)
            .execute()
        )
        rows = response.data if response and response.data is not None else []
        logger.info("Registro actualizado en Supabase | table=%s id=%s", table, record_id)
        return {"ok": True, "data": rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en update_record | table=%s id=%s error_type=%s detail=%s",
            table,
            record_id,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}


def soft_delete(
    table: str,
    record_id: Any,
    id_column: str = "id",
) -> dict[str, Any]:
    """
    Único mecanismo de baja permitido en INTERNET MH (Regla 3 de AGENTS.md).
    Prohibido el borrado físico; marca deleted_at con timestamp UTC ISO-8601.
    """
    if table not in SOFT_DELETE_TABLES:
        msg = f"Soft delete no permitido para la tabla '{table}'"
        logger.warning("Intento de soft_delete rechazado | table=%s id=%s", table, record_id)
        return {"ok": False, "data": [], "error": msg}

    client = get_supabase_client()
    if client is None:
        return {"ok": False, "data": [], "error": "Cliente Supabase no disponible"}

    now_iso = datetime.now(timezone.utc).isoformat()
    payload: dict[str, Any] = {"deleted_at": now_iso}
    if table in TABLES_WITH_UPDATED_AT:
        payload["updated_at"] = now_iso

    try:
        response = (
            client.table(table)
            .update(payload)
            .eq(id_column, record_id)
            .is_("deleted_at", "null")
            .execute()
        )
        rows = response.data if response and response.data is not None else []
        logger.info(
            "Soft delete aplicado en Supabase | table=%s id=%s deleted_at=%s",
            table,
            record_id,
            now_iso,
        )
        return {"ok": True, "data": rows, "error": None}
    except Exception as exc:
        detail = _summarize_exception(exc)
        logger.error(
            "Error en soft_delete | table=%s id=%s error_type=%s detail=%s",
            table,
            record_id,
            exc.__class__.__name__,
            detail,
        )
        return {"ok": False, "data": [], "error": detail}
