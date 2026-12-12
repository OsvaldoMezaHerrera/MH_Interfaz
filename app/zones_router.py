import html
import logging
import os
import re
import threading
import time
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.auth import get_client_ip, get_session_from_request
from app.supabase_client import insert_record, select_records, update_record
from app.sync_service import DEFAULT_ZONE_COLOR, sanitize_color_hex
from app.telegram_notifier import enviar_confirmacion_telegram

logger = logging.getLogger("isp_monitor.zones")

router = APIRouter(prefix="/api", tags=["zones"])

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_WHITESPACE_RE = re.compile(r"\s+")

# Regla 4 de AGENTS.md: Limitar ediciones masivas a máx. 5 cambios por minuto por sesión
MAX_EDITS_PER_MINUTE = 5
EDIT_WINDOW_SECONDS = 60.0
_edit_rate_lock = threading.Lock()
_edits_by_session: dict[str, list[float]] = {}


class ZoneCreatePayload(BaseModel):
    name: str = ""
    color_hex: str = "#198754"
    description: Optional[str] = None


class SubscriberZonePatchPayload(BaseModel):
    zone_id: UUID


def _get_authenticated_session(request: Request) -> Optional[dict[str, Any]]:
    session = getattr(request.state, "session", None)
    if isinstance(session, dict) and session.get("operator"):
        return session
    return get_session_from_request(request)


def _normalize_zone_name(raw_name: str) -> str:
    return _WHITESPACE_RE.sub(" ", (raw_name or "").strip())


def _check_session_edit_quota(session_key: str) -> tuple[bool, int]:
    """
    Verifica si la sesión actual aún dispone de cupo dentro del límite de
    5 ediciones por minuto (sin consumirlo todavía).
    Retorna (allowed, retry_after_seconds).
    """
    now = time.monotonic()
    cutoff = now - EDIT_WINDOW_SECONDS
    with _edit_rate_lock:
        recent = [ts for ts in _edits_by_session.get(session_key, []) if ts > cutoff]
        if recent:
            _edits_by_session[session_key] = recent
        else:
            _edits_by_session.pop(session_key, None)

        if len(recent) >= MAX_EDITS_PER_MINUTE:
            oldest = min(recent)
            retry_secs = max(1, int(round((oldest + EDIT_WINDOW_SECONDS) - now)))
            return False, retry_secs
        return True, 0


def _consume_session_edit_quota(session_key: str) -> None:
    now = time.monotonic()
    cutoff = now - EDIT_WINDOW_SECONDS
    with _edit_rate_lock:
        recent = [ts for ts in _edits_by_session.get(session_key, []) if ts > cutoff]
        recent.append(now)
        _edits_by_session[session_key] = recent


def _record_audit_and_notify_telegram(
    *,
    actor_label: str,
    actor_ip: str,
    action_type: str,
    target_table: str,
    target_id: str,
    summary_text: str,
    telegram_html: str,
    old_value: Optional[dict[str, Any]],
    new_value: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """
    Inserta registro inmutable en public.audit_logs y envía solicitud de confirmación
    humana con botón de reversión por Telegram (Regla 4 de AGENTS.md).
    Jamás propaga excepciones si falla Telegram o la red.
    """
    audit_payload = {
        "actor_label": actor_label,
        "actor_ip": actor_ip,
        "action_type": action_type,
        "target_table": target_table,
        "target_id": target_id,
        "summary_text": summary_text,
        "old_value": old_value,
        "new_value": new_value,
        "telegram_status": "PENDIENTE",
    }

    audit_res = insert_record("audit_logs", audit_payload)
    if not audit_res.get("ok") or not audit_res.get("data"):
        logger.error(
            "No se pudo guardar registro en audit_logs | action=%s target=%s error=%s",
            action_type,
            target_id,
            audit_res.get("error"),
        )
        return None

    audit_row = audit_res["data"][0]
    audit_id = audit_row.get("id")
    revert_token = str(audit_row.get("revert_token") or "")

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    sent = enviar_confirmacion_telegram(
        bot_token=bot_token,
        chat_id=chat_id,
        mensaje=telegram_html,
        revert_token=revert_token,
    )
    if not sent and audit_id is not None:
        update_record("audit_logs", audit_id, {"telegram_status": "ERROR_ENVIO"})

    return audit_row


@router.get("/zones")
def listar_zonas_activas(request: Request):
    session = _get_authenticated_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "detail": "Sesión requerida."},
        )

    res = select_records(
        "zones",
        columns="id,name,color_hex,description,created_at",
        order_by="name",
        ascending=True,
    )
    if not res.get("ok"):
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": f"No se pudieron consultar las zonas: {res.get('error')}",
                "zones": [],
            },
        )

    zones = []
    for row in res.get("data") or []:
        zones.append(
            {
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or ""),
                "color_hex": sanitize_color_hex(row.get("color_hex")),
                "description": row.get("description") or "",
                "created_at": row.get("created_at"),
            }
        )

    return {"ok": True, "zones": zones}


@router.post("/zones", status_code=201)
def crear_zona(request: Request, payload: ZoneCreatePayload):
    session = _get_authenticated_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "detail": "Sesión requerida."},
        )

    clean_name = _normalize_zone_name(payload.name)
    if len(clean_name) < 2 or len(clean_name) > 80:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "detail": "El nombre de la zona debe tener entre 2 y 80 caracteres.",
            },
        )

    raw_color = (payload.color_hex or DEFAULT_ZONE_COLOR).strip()
    if not _HEX_COLOR_RE.match(raw_color):
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "detail": "El color debe estar en formato hexadecimal válido (ej. #0d6efd).",
            },
        )

    clean_desc = (payload.description or "").strip() or None
    if clean_desc and len(clean_desc) > 250:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "detail": "La descripción no puede exceder 250 caracteres.",
            },
        )

    existing_res = select_records(
        "zones",
        columns="id,name,color_hex,description,deleted_at,created_at",
        include_deleted=True,
    )
    if not existing_res.get("ok"):
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": f"Error al validar zonas existentes en Supabase: {existing_res.get('error')}",
            },
        )

    soft_deleted_match: Optional[dict[str, Any]] = None
    target_lower = clean_name.lower()
    for row in existing_res.get("data") or []:
        existing_name = _normalize_zone_name(str(row.get("name") or ""))
        if existing_name.lower() == target_lower:
            if row.get("deleted_at") is None:
                return JSONResponse(
                    status_code=409,
                    content={
                        "ok": False,
                        "detail": f"Ya existe una etiqueta de zona activa llamada '{existing_name}'.",
                    },
                )
            soft_deleted_match = row

    actor_label = str(session.get("operator") or "Desconocido")
    actor_ip = get_client_ip(request)

    if soft_deleted_match is not None:
        zone_id = str(soft_deleted_match["id"])
        upd_res = update_record(
            "zones",
            zone_id,
            {
                "name": clean_name,
                "color_hex": raw_color,
                "description": clean_desc,
                "deleted_at": None,
            },
        )
        if not upd_res.get("ok") or not upd_res.get("data"):
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "detail": f"No se pudo reactivar la zona en Supabase: {upd_res.get('error')}",
                },
            )
        created_zone = upd_res["data"][0]
    else:
        ins_res = insert_record(
            "zones",
            {
                "name": clean_name,
                "color_hex": raw_color,
                "description": clean_desc,
            },
        )
        if not ins_res.get("ok") or not ins_res.get("data"):
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "detail": f"No se pudo crear la zona en Supabase: {ins_res.get('error')}",
                },
            )
        created_zone = ins_res["data"][0]

    zone_out = {
        "id": str(created_zone.get("id") or ""),
        "name": str(created_zone.get("name") or clean_name),
        "color_hex": sanitize_color_hex(created_zone.get("color_hex") or raw_color),
        "description": created_zone.get("description") or "",
        "created_at": created_zone.get("created_at"),
    }

    summary = f"{actor_label} creó la etiqueta de zona '{zone_out['name']}' ({zone_out['color_hex']})"
    tg_msg = (
        "🏷️ <b>NUEVA ZONA CREADA — INTERNET MH</b>\n"
        f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
        f"📍 <b>Zona:</b> <b>{html.escape(zone_out['name'])}</b> (<code>{html.escape(zone_out['color_hex'])}</code>)\n"
        f"📝 <b>Descripción:</b> {html.escape(zone_out['description'] or 'Sin descripción')}"
    )
    _record_audit_and_notify_telegram(
        actor_label=actor_label,
        actor_ip=actor_ip,
        action_type="CREATE_ZONE",
        target_table="zones",
        target_id=zone_out["id"],
        summary_text=summary,
        telegram_html=tg_msg,
        old_value=None,
        new_value={"name": zone_out["name"], "color_hex": zone_out["color_hex"], "description": clean_desc},
    )

    return JSONResponse(status_code=201, content={"ok": True, "zone": zone_out})


@router.patch("/subscribers/{subscriber_id}/zone")
def actualizar_zona_suscriptor(
    subscriber_id: UUID,
    payload: SubscriberZonePatchPayload,
    request: Request,
):
    session = _get_authenticated_session(request)
    if session is None:
        return JSONResponse(
            status_code=401,
            content={"ok": False, "detail": "Sesión requerida."},
        )

    actor_label = str(session.get("operator") or "Desconocido")
    actor_ip = get_client_ip(request)
    session_key = str(session.get("sid") or f"{actor_label}:{actor_ip}")

    allowed, retry_secs = _check_session_edit_quota(session_key)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "detail": (
                    f"Límite de seguridad: máximo {MAX_EDITS_PER_MINUTE} cambios por minuto por sesión. "
                    f"Espera {retry_secs} s antes de continuar."
                ),
                "retry_after_seconds": retry_secs,
            },
        )

    sub_id_str = str(subscriber_id)
    new_zone_id_str = str(payload.zone_id)

    sub_res = select_records(
        "subscribers",
        columns="id,onu_code,olt_description,full_name,zone_id,status",
        filters={"id": sub_id_str},
        limit=1,
    )
    if not sub_res.get("ok"):
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": f"Error al consultar suscriptor en Supabase: {sub_res.get('error')}",
            },
        )
    if not sub_res.get("data"):
        return JSONResponse(
            status_code=404,
            content={"ok": False, "detail": "Suscriptor no encontrado o dado de baja."},
        )

    subscriber = sub_res["data"][0]

    target_zone_res = select_records(
        "zones",
        columns="id,name,color_hex,description",
        filters={"id": new_zone_id_str},
        limit=1,
    )
    if not target_zone_res.get("ok"):
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": f"Error al validar la zona seleccionada: {target_zone_res.get('error')}",
            },
        )
    if not target_zone_res.get("data"):
        return JSONResponse(
            status_code=404,
            content={"ok": False, "detail": "La zona seleccionada no existe o no está activa."},
        )

    target_zone = target_zone_res["data"][0]
    zone_out = {
        "id": str(target_zone.get("id") or new_zone_id_str),
        "name": str(target_zone.get("name") or ""),
        "color_hex": sanitize_color_hex(target_zone.get("color_hex")),
        "description": target_zone.get("description") or "",
    }

    old_zone_id_str = str(subscriber.get("zone_id") or "")
    if old_zone_id_str == new_zone_id_str:
        return {
            "ok": True,
            "unchanged": True,
            "subscriber_id": sub_id_str,
            "zone": zone_out,
            "actor_label": actor_label,
        }

    old_zone_name = "Sin Zona Asignada"
    if old_zone_id_str:
        old_zone_res = select_records(
            "zones",
            columns="id,name",
            filters={"id": old_zone_id_str},
            include_deleted=True,
            limit=1,
        )
        if old_zone_res.get("ok") and old_zone_res.get("data"):
            old_zone_name = str(old_zone_res["data"][0].get("name") or old_zone_name)

    upd_res = update_record(
        "subscribers",
        sub_id_str,
        {"zone_id": new_zone_id_str},
    )
    if not upd_res.get("ok"):
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": f"No se pudo actualizar la zona del suscriptor: {upd_res.get('error')}",
            },
        )

    _consume_session_edit_quota(session_key)

    onu_code = str(subscriber.get("onu_code") or "")
    full_name = str(subscriber.get("full_name") or onu_code)
    summary = (
        f"{actor_label} cambió zona de {full_name} ({onu_code}): "
        f"{old_zone_name} -> {zone_out['name']}"
    )
    tg_msg = (
        "📍 <b>CAMBIO DE ZONA — INTERNET MH</b>\n"
        f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
        f"🏠 <b>Suscriptor:</b> <b>{html.escape(full_name)}</b> (<code>{html.escape(onu_code)}</code>)\n"
        f"🔄 <b>Cambio:</b> <code>{html.escape(old_zone_name)}</code> ➡️ <b>{html.escape(zone_out['name'])}</b>"
    )

    _record_audit_and_notify_telegram(
        actor_label=actor_label,
        actor_ip=actor_ip,
        action_type="UPDATE_SUBSCRIBER_ZONE",
        target_table="subscribers",
        target_id=sub_id_str,
        summary_text=summary,
        telegram_html=tg_msg,
        old_value={"zone_id": old_zone_id_str, "zone_name": old_zone_name},
        new_value={"zone_id": new_zone_id_str, "zone_name": zone_out["name"]},
    )

    return {
        "ok": True,
        "unchanged": False,
        "subscriber_id": sub_id_str,
        "zone": zone_out,
        "actor_label": actor_label,
    }
