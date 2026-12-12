import html
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.auth import get_client_ip
from app.billing_service import current_billing_month, ensure_current_month_payments, is_valid_month
from app.supabase_client import insert_record, select_records, update_record, upsert_ignore_duplicates
from app.sync_service import _fetch_hardware_snapshot
from app.telegram_notifier import enviar_alerta_telegram
from app.zones_router import (
    _check_session_edit_quota,
    _consume_session_edit_quota,
    _get_authenticated_session,
    _record_audit_and_notify_telegram,
)

logger = logging.getLogger("isp_monitor.clients")

router = APIRouter(prefix="/api/clients", tags=["clients"])

PAYMENT_METHODS = ("Efectivo", "Transferencia", "Otro")
SUBSCRIBER_STATUSES = ("ACTIVO", "SUSPENDIDO")

_alert_lock = threading.Lock()
_last_block_alert: dict[str, float] = {}


class ClientPatchPayload(BaseModel):
    full_name: Optional[str] = None
    phone: Optional[str] = None
    address_notes: Optional[str] = None
    billing_day: Optional[int] = None
    monthly_fee: Optional[float] = None
    status: Optional[str] = None


class TogglePaymentPayload(BaseModel):
    billing_month: Optional[str] = None
    is_paid: Optional[bool] = None  # None => alternar
    amount_paid: Optional[float] = None
    payment_method: Optional[str] = None


def _err(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "detail": detail})


def _session_or_401(request: Request):
    session = _get_authenticated_session(request)
    if session is None:
        return None, _err(401, "Sesión requerida.")
    return session, None


def _quota_or_429(session_key: str, actor_label: str, actor_ip: str) -> Optional[JSONResponse]:
    allowed, retry = _check_session_edit_quota(session_key)
    if allowed:
        return None
    now = time.monotonic()
    send = False
    with _alert_lock:
        if now - _last_block_alert.get(session_key, -1e9) > 60:
            _last_block_alert[session_key] = now
            send = True
    if send:
        enviar_alerta_telegram(
            os.getenv("TELEGRAM_BOT_TOKEN", ""),
            os.getenv("TELEGRAM_CHAT_ID", ""),
            "🚨 <b>EDICIÓN MASIVA BLOQUEADA — INTERNET MH</b>\n"
            f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
            f"🌐 <b>IP:</b> <code>{html.escape(actor_ip)}</code>\n"
            "Se superó el límite de 5 modificaciones por minuto.",
        )
    resp = _err(429, f"Demasiadas modificaciones. Espera {retry} s e inténtalo de nuevo.")
    resp.headers["Retry-After"] = str(retry)
    return resp


def _money(v: Any) -> float:
    try:
        return float(Decimal(str(v or 0)))
    except (InvalidOperation, ValueError):
        return 0.0


def _fmt_money(v: Any) -> str:
    return f"${_money(v):,.2f}"


def _clean(text: Optional[str], limit: int) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


class ClientCreatePayload(BaseModel):
    full_name: str
    phone: Optional[str] = None
    address_notes: Optional[str] = None
    zone_id: UUID
    onu_code: str
    pppoe_username: Optional[str] = None
    billing_day: int = 1
    monthly_fee: float = 300.0


@router.get("/available-networks")
def redes_disponibles(request: Request):
    """ONUs de la OLT y sesiones PPPoE de MikroTik, marcando cuáles ya están asignadas."""
    session, err = _session_or_401(request)
    if err:
        return err

    subs = select_records("subscribers", columns="id,full_name,onu_code,pppoe_username")
    if not subs.get("ok"):
        return _err(503, f"No se pudo consultar clientes: {subs.get('error')}")
    by_onu, by_pppoe = {}, {}
    for s in subs.get("data") or []:
        if s.get("onu_code"):
            by_onu[str(s["onu_code"]).strip()] = s.get("full_name") or ""
        if s.get("pppoe_username"):
            by_pppoe[str(s["pppoe_username"]).strip().lower()] = s.get("full_name") or ""

    warnings: list[str] = []
    try:
        datos_olt, datos_mk = _fetch_hardware_snapshot(
            os.getenv("OLT_HOST", "192.168.8.200"),
            os.getenv("OLT_USER", "admin"),
            os.getenv("OLT_PASSWORD", ""),
            os.getenv("MIKROTIK_HOST", "192.168.8.254"),
            os.getenv("MIKROTIK_USER", "admin"),
            os.getenv("MIKROTIK_PASSWORD", ""),
        )
    except Exception as exc:
        logger.error("available-networks: fallo de hardware | %s", exc.__class__.__name__)
        datos_olt, datos_mk = {"error": "Fallo consultando equipos"}, []

    onus = []
    if isinstance(datos_olt, dict) and datos_olt.get("error"):
        warnings.append(f"OLT: {datos_olt['error']}. Puedes escribir el código ONU manualmente.")
    else:
        for o in datos_olt or []:
            code = str(o.get("id") or "").strip()
            if not code:
                continue
            onus.append({
                "onu_code": code,
                "status": o.get("status") or "",
                "description": o.get("descripcion") or "",
                "assigned": code in by_onu,
                "assigned_to": by_onu.get(code),
            })
    pppoe = []
    if not datos_mk:
        warnings.append("MikroTik: sin sesiones PPPoE activas o sin acceso al router.")
    for m in datos_mk or []:
        name = str(m.get("nombre_usuario") or "").strip()
        if not name:
            continue
        pppoe.append({
            "username": name,
            "ip": m.get("direccion_ip") or "",
            "assigned": name.lower() in by_pppoe,
            "assigned_to": by_pppoe.get(name.lower()),
        })
    onus.sort(key=lambda x: (x["assigned"], x["onu_code"]))
    pppoe.sort(key=lambda x: (x["assigned"], x["username"].lower()))
    return {"ok": True, "onus": onus, "pppoe": pppoe, "warnings": warnings}


@router.post("")
def crear_cliente(payload: ClientCreatePayload, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor_label = str(session.get("operator") or "Desconocido")
    actor_ip = get_client_ip(request)
    session_key = str(session.get("sid") or f"{actor_label}:{actor_ip}")
    blocked = _quota_or_429(session_key, actor_label, actor_ip)
    if blocked:
        return blocked

    name = _clean(payload.full_name, 120)
    if not name:
        return _err(400, "El nombre completo es obligatorio.")
    onu_code = _clean(payload.onu_code, 60)
    if not onu_code or not re.fullmatch(r"[A-Za-z0-9/:._\- ]{1,60}", onu_code):
        return _err(400, "Código de ONU obligatorio y válido (ej. GPON0/1:1).")
    phone = _clean(payload.phone, 30)
    if phone and not re.fullmatch(r"[0-9+()\-\s]{3,30}", phone):
        return _err(400, "Teléfono inválido.")
    if not 1 <= payload.billing_day <= 31:
        return _err(400, "El día de pago debe estar entre 1 y 31.")
    if payload.monthly_fee < 0 or payload.monthly_fee > 100000:
        return _err(400, "Mensualidad inválida.")
    pppoe = _clean(payload.pppoe_username, 80) or None

    zone = select_records("zones", filters={"id": str(payload.zone_id)}, limit=1)
    if not zone.get("ok"):
        return _err(503, f"No se pudo consultar zonas: {zone.get('error')}")
    if not zone.get("data"):
        return _err(400, "La zona seleccionada no existe o está inactiva.")

    # Unicidad de ONU (incluye clientes dados de baja: la columna es UNIQUE) y PPPoE
    dup = select_records("subscribers", columns="id,full_name,onu_code,pppoe_username,deleted_at", include_deleted=True)
    if not dup.get("ok"):
        return _err(503, f"No se pudo validar duplicados: {dup.get('error')}")
    for s in dup.get("data") or []:
        if str(s.get("onu_code") or "").strip() == onu_code:
            who = "un cliente dado de baja" if s.get("deleted_at") else f"'{s.get('full_name')}'"
            return _err(409, f"La ONU {onu_code} ya está registrada para {who}.")
        if pppoe and not s.get("deleted_at") and str(s.get("pppoe_username") or "").strip().lower() == pppoe.lower():
            return _err(409, f"El usuario PPPoE '{pppoe}' ya está asignado a '{s.get('full_name')}'.")

    row = {
        "onu_code": onu_code,
        "pppoe_username": pppoe,
        "full_name": name,
        "phone": phone or None,
        "address_notes": _clean(payload.address_notes, 300) or None,
        "zone_id": str(payload.zone_id),
        "billing_day": payload.billing_day,
        "monthly_fee": round(payload.monthly_fee, 2),
        "status": "ACTIVO",
    }
    ins = insert_record("subscribers", row)
    if not ins.get("ok") or not ins.get("data"):
        return _err(503, f"No se pudo registrar el cliente: {ins.get('error')}")
    sub = ins["data"][0]
    sid = str(sub["id"])
    _consume_session_edit_quota(session_key)

    month = current_billing_month()
    pay = upsert_ignore_duplicates(
        "monthly_payments",
        {"subscriber_id": sid, "billing_month": month, "amount_due": row["monthly_fee"], "is_paid": False},
        on_conflict="subscriber_id,billing_month",
    )
    if not pay.get("ok"):
        logger.error("No se pudo generar el pago inicial de %s: %s", sid, pay.get("error"))

    zone_name = str(zone["data"][0].get("name") or "")
    new_value = {k: row[k] for k in ("full_name", "phone", "address_notes", "zone_id", "onu_code", "pppoe_username", "billing_day", "monthly_fee")}
    tg = (
        "🆕 <b>CLIENTE REGISTRADO — INTERNET MH</b>\n"
        f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
        f"🧑 <b>Cliente:</b> {html.escape(name)}\n"
        f"📍 <b>Zona:</b> {html.escape(zone_name)}\n"
        f"📡 <b>ONU:</b> <code>{html.escape(onu_code)}</code> | PPPoE: <code>{html.escape(pppoe or '—')}</code>\n"
        f"📅 <b>Día de pago:</b> {row['billing_day']} | 💲 {_fmt_money(row['monthly_fee'])}"
    )
    _record_audit_and_notify_telegram(
        actor_label=actor_label,
        actor_ip=actor_ip,
        action_type="CREATE_SUBSCRIBER",
        target_table="subscribers",
        target_id=sid,
        summary_text=f"{actor_label} registró al cliente '{name}' ({onu_code})",
        telegram_html=tg,
        old_value=None,
        new_value=new_value,
    )
    return JSONResponse(status_code=201, content={"ok": True, "subscriber_id": sid, "actor_label": actor_label})


@router.get("")
def listar_clientes(request: Request, month: Optional[str] = None):
    session, err = _session_or_401(request)
    if err:
        return err
    current = current_billing_month()
    billing_month = (month or current).strip()
    if not is_valid_month(billing_month):
        return _err(400, "Mes inválido. Usa el formato YYYY-MM.")

    if billing_month == current:
        ens = ensure_current_month_payments(billing_month)
        if not ens.get("ok"):
            logger.error("ensure_current_month_payments falló: %s", ens.get("error"))

    summary = select_records("v_subscriber_debt_summary")
    if not summary.get("ok"):
        return _err(503, f"No se pudo consultar clientes: {summary.get('error')}")
    pays = select_records("monthly_payments", filters={"billing_month": billing_month})
    if not pays.get("ok"):
        return _err(503, f"No se pudo consultar pagos: {pays.get('error')}")

    pay_by_sub = {str(p["subscriber_id"]): p for p in pays.get("data") or []}
    clients = []
    for r in summary.get("data") or []:
        if r.get("status") == "BAJA":
            continue
        sid = str(r["subscriber_id"])
        p = pay_by_sub.get(sid)
        clients.append(
            {
                "subscriber_id": sid,
                "onu_code": r.get("onu_code") or "",
                "full_name": r.get("full_name") or "",
                "phone": r.get("phone") or "",
                "zone_id": str(r.get("zone_id") or ""),
                "zone_name": r.get("zone_name") or "",
                "zone_color": r.get("zone_color") or "#6c757d",
                "billing_day": int(r.get("billing_day") or 1),
                "monthly_fee": _money(r.get("monthly_fee")),
                "status": r.get("status") or "ACTIVO",
                "unpaid_months_count": int(r.get("unpaid_months_count") or 0),
                "total_debt_amount": _money(r.get("total_debt_amount")),
                "payment": None
                if p is None
                else {
                    "id": str(p["id"]),
                    "is_paid": bool(p.get("is_paid")),
                    "amount_due": _money(p.get("amount_due")),
                    "amount_paid": _money(p.get("amount_paid")),
                    "payment_method": p.get("payment_method"),
                    "paid_at": p.get("paid_at"),
                    "updated_by": p.get("updated_by"),
                },
            }
        )
    clients.sort(key=lambda c: (c["billing_day"], c["full_name"].casefold()))
    return {"ok": True, "month": billing_month, "clients": clients}


@router.patch("/{subscriber_id}")
def editar_cliente(subscriber_id: UUID, payload: ClientPatchPayload, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor_label = str(session.get("operator") or "Desconocido")
    actor_ip = get_client_ip(request)
    session_key = str(session.get("sid") or f"{actor_label}:{actor_ip}")
    blocked = _quota_or_429(session_key, actor_label, actor_ip)
    if blocked:
        return blocked

    changes: dict[str, Any] = {}
    if payload.full_name is not None:
        name = _clean(payload.full_name, 120)
        if not name:
            return _err(400, "El nombre no puede estar vacío.")
        changes["full_name"] = name
    if payload.phone is not None:
        phone = _clean(payload.phone, 30)
        if phone and not re.fullmatch(r"[0-9+()\-\s]{3,30}", phone):
            return _err(400, "Teléfono inválido.")
        changes["phone"] = phone or None
    if payload.address_notes is not None:
        changes["address_notes"] = _clean(payload.address_notes, 300) or None
    if payload.billing_day is not None:
        if not 1 <= payload.billing_day <= 31:
            return _err(400, "El día de pago debe estar entre 1 y 31.")
        changes["billing_day"] = payload.billing_day
    if payload.monthly_fee is not None:
        if payload.monthly_fee < 0 or payload.monthly_fee > 100000:
            return _err(400, "Mensualidad inválida.")
        changes["monthly_fee"] = round(payload.monthly_fee, 2)
    if payload.status is not None:
        if payload.status not in SUBSCRIBER_STATUSES:
            return _err(400, "Estado inválido (ACTIVO / SUSPENDIDO).")
        changes["status"] = payload.status
    if not changes:
        return _err(400, "No se enviaron campos para editar.")

    sid = str(subscriber_id)
    cur = select_records("subscribers", filters={"id": sid}, limit=1)
    if not cur.get("ok"):
        return _err(503, f"No se pudo consultar el cliente: {cur.get('error')}")
    if not cur.get("data"):
        return _err(404, "Cliente no encontrado.")
    row = cur["data"][0]

    old_value, new_value = {}, {}
    for k, v in changes.items():
        if k == "monthly_fee":
            same = _money(row.get(k)) == _money(v)
        else:
            same = (row.get(k) or None) == (v or None) if isinstance(v, (str, type(None))) else row.get(k) == v
        if not same:
            old_value[k] = row.get(k)
            new_value[k] = v
    if not new_value:
        return {"ok": True, "unchanged": True, "subscriber_id": sid}

    upd = update_record("subscribers", sid, new_value)
    if not upd.get("ok") or not upd.get("data"):
        return _err(503, f"No se pudo actualizar: {upd.get('error')}")
    _consume_session_edit_quota(session_key)

    def fmt(d: dict) -> str:
        return ", ".join(f"{k}={d[k]}" for k in d)

    summary = f"{actor_label} editó a '{row.get('full_name')}': {fmt(old_value)} → {fmt(new_value)}"
    tg = (
        "✏️ <b>CLIENTE EDITADO — INTERNET MH</b>\n"
        f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
        f"🧑 <b>Cliente:</b> {html.escape(str(row.get('full_name')))}\n"
        f"⬅️ <b>Antes:</b> {html.escape(fmt(old_value))}\n"
        f"➡️ <b>Ahora:</b> {html.escape(fmt(new_value))}"
    )
    _record_audit_and_notify_telegram(
        actor_label=actor_label,
        actor_ip=actor_ip,
        action_type="UPDATE_SUBSCRIBER",
        target_table="subscribers",
        target_id=sid,
        summary_text=summary,
        telegram_html=tg,
        old_value=old_value,
        new_value=new_value,
    )
    return {"ok": True, "subscriber_id": sid, "changes": new_value, "actor_label": actor_label}


@router.post("/{subscriber_id}/toggle-payment")
def alternar_pago(subscriber_id: UUID, payload: TogglePaymentPayload, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor_label = str(session.get("operator") or "Desconocido")
    actor_ip = get_client_ip(request)
    session_key = str(session.get("sid") or f"{actor_label}:{actor_ip}")
    blocked = _quota_or_429(session_key, actor_label, actor_ip)
    if blocked:
        return blocked

    billing_month = (payload.billing_month or current_billing_month()).strip()
    if not is_valid_month(billing_month):
        return _err(400, "Mes inválido. Usa el formato YYYY-MM.")
    method = payload.payment_method
    if method is not None and method not in PAYMENT_METHODS:
        return _err(400, "Método de pago inválido (Efectivo, Transferencia, Otro).")
    if payload.amount_paid is not None and payload.amount_paid < 0:
        return _err(400, "Monto pagado inválido.")

    sid = str(subscriber_id)
    sub = select_records("subscribers", filters={"id": sid}, limit=1)
    if not sub.get("ok"):
        return _err(503, f"No se pudo consultar el cliente: {sub.get('error')}")
    if not sub.get("data"):
        return _err(404, "Cliente no encontrado.")
    sub_row = sub["data"][0]

    def fetch_payment():
        return select_records(
            "monthly_payments",
            filters={"subscriber_id": sid, "billing_month": billing_month},
            limit=1,
        )

    pay = fetch_payment()
    if not pay.get("ok"):
        return _err(503, f"No se pudo consultar el pago: {pay.get('error')}")
    if not pay.get("data"):
        ins = upsert_ignore_duplicates(
            "monthly_payments",
            {
                "subscriber_id": sid,
                "billing_month": billing_month,
                "amount_due": _money(sub_row.get("monthly_fee")),
                "is_paid": False,
            },
            on_conflict="subscriber_id,billing_month",
        )
        if not ins.get("ok"):
            return _err(503, f"No se pudo crear el registro de pago: {ins.get('error')}")
        pay = fetch_payment()
        if not pay.get("data"):
            return _err(503, "No se pudo obtener el registro de pago.")
    row = pay["data"][0]

    fields = ("is_paid", "amount_paid", "payment_method", "paid_at", "updated_by")
    old_value = {k: row.get(k) for k in fields}
    target_paid = (not bool(row.get("is_paid"))) if payload.is_paid is None else payload.is_paid
    if target_paid:
        amount = payload.amount_paid if payload.amount_paid is not None else _money(row.get("amount_due"))
        new_value = {
            "is_paid": True,
            "amount_paid": round(amount, 2),
            "payment_method": method or "Efectivo",
            "paid_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": actor_label,
        }
    else:
        new_value = {
            "is_paid": False,
            "amount_paid": 0,
            "payment_method": None,
            "paid_at": None,
            "updated_by": actor_label,
        }

    upd = update_record("monthly_payments", row["id"], new_value)
    if not upd.get("ok") or not upd.get("data"):
        return _err(503, f"No se pudo actualizar el pago: {upd.get('error')}")
    _consume_session_edit_quota(session_key)

    estado = "PAGADO ✅" if target_paid else "NO PAGADO ❌"
    name = str(sub_row.get("full_name") or "")
    summary = f"{actor_label} marcó {estado} a '{name}' ({billing_month})"
    tg = (
        "💵 <b>PAGO ACTUALIZADO — INTERNET MH</b>\n"
        f"👤 <b>Operador:</b> <code>{html.escape(actor_label)}</code>\n"
        f"🧑 <b>Cliente:</b> {html.escape(name)}\n"
        f"📅 <b>Mes:</b> <code>{billing_month}</code>\n"
        f"📌 <b>Estado:</b> {estado}\n"
        f"💲 <b>Monto:</b> {_fmt_money(new_value['amount_paid'])}"
        + (f" ({html.escape(new_value['payment_method'])})" if new_value["payment_method"] else "")
    )
    _record_audit_and_notify_telegram(
        actor_label=actor_label,
        actor_ip=actor_ip,
        action_type="TOGGLE_PAYMENT",
        target_table="monthly_payments",
        target_id=str(row["id"]),
        summary_text=summary,
        telegram_html=tg,
        old_value=old_value,
        new_value=new_value,
    )
    return {
        "ok": True,
        "subscriber_id": sid,
        "billing_month": billing_month,
        "payment": {"id": str(row["id"]), **new_value, "amount_due": _money(row.get("amount_due"))},
    }
