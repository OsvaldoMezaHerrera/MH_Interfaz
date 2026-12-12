import html
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.auth import get_client_ip
from app.billing_service import current_billing_month, is_valid_month
from app.clients_router import _err, _quota_or_429, _session_or_401
from app.finance_service import CATEGORIES, close_month_and_rollover, get_closure, get_history_series, get_monthly_metrics, list_expenses
from app.supabase_client import insert_record, select_records, update_record
from app.zones_router import _consume_session_edit_quota, _record_audit_and_notify_telegram

logger = logging.getLogger("isp_monitor.finance_router")
router = APIRouter(prefix="/api/finance", tags=["finance"])


class ExpensePayload(BaseModel):
    billing_month: Optional[str] = None
    category: str
    description: str
    amount: float
    expense_date: Optional[str] = None


class CloseMonthPayload(BaseModel):
    month: Optional[str] = None
    dry_run: bool = True


def _expense_out(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(e["id"]),
        "billing_month": e.get("billing_month"),
        "category": e.get("category"),
        "description": e.get("description") or "",
        "amount": float(e.get("amount") or 0),
        "expense_date": e.get("expense_date"),
        "created_by": e.get("created_by") or "",
    }


@router.get("/summary")
def resumen_finanzas(request: Request, month: Optional[str] = None):
    session, err = _session_or_401(request)
    if err:
        return err
    billing_month = (month or current_billing_month()).strip()
    if not is_valid_month(billing_month):
        return _err(400, "Mes inválido. Usa el formato YYYY-MM.")
    metrics = get_monthly_metrics(billing_month)
    if not metrics.get("ok"):
        return _err(503, f"No se pudieron calcular métricas: {metrics.get('error')}")
    exp = list_expenses(billing_month)
    if not exp["ok"]:
        return _err(503, f"No se pudieron consultar gastos: {exp['error']}")
    return {
        "ok": True,
        "month": billing_month,
        "metrics": metrics,
        "expenses": [_expense_out(e) for e in exp["data"]],
        "history": get_history_series(12),
    }


@router.post("/expenses")
def registrar_gasto(payload: ExpensePayload, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor = str(session.get("operator") or "Desconocido")
    ip = get_client_ip(request)
    key = str(session.get("sid") or f"{actor}:{ip}")
    blocked = _quota_or_429(key, actor, ip)
    if blocked:
        return blocked

    month = (payload.billing_month or current_billing_month()).strip()
    if not is_valid_month(month):
        return _err(400, "Mes inválido. Usa el formato YYYY-MM.")
    if payload.category not in CATEGORIES:
        return _err(400, "Categoría inválida.")
    desc = re.sub(r"\s+", " ", payload.description or "").strip()[:200]
    if not desc:
        return _err(400, "La descripción es obligatoria.")
    if not (0 < payload.amount <= 10_000_000):
        return _err(400, "El monto debe ser mayor a 0.")
    try:
        exp_date = date.fromisoformat(payload.expense_date) if payload.expense_date else date.today()
    except ValueError:
        return _err(400, "Fecha inválida (YYYY-MM-DD).")
    if get_closure(month):
        return _err(409, "Ese mes ya está cerrado; no admite nuevos gastos.")

    res = insert_record("expenses", {
        "billing_month": month, "category": payload.category, "description": desc,
        "amount": round(payload.amount, 2), "expense_date": exp_date.isoformat(), "created_by": actor,
    })
    if not res.get("ok") or not res.get("data"):
        return _err(503, f"No se pudo registrar el gasto: {res.get('error')}")
    row = res["data"][0]
    _consume_session_edit_quota(key)

    new_value = {"billing_month": month, "category": payload.category, "description": desc,
                 "amount": row.get("amount"), "expense_date": exp_date.isoformat()}
    _record_audit_and_notify_telegram(
        actor_label=actor, actor_ip=ip, action_type="CREATE_EXPENSE", target_table="expenses",
        target_id=str(row["id"]),
        summary_text=f"{actor} registró gasto {payload.category} ${payload.amount:,.2f}: {desc} ({month})",
        telegram_html=(
            "🧾 <b>NUEVO GASTO — INTERNET MH</b>\n"
            f"👤 <b>Operador:</b> <code>{html.escape(actor)}</code>\n"
            f"📅 <b>Mes:</b> <code>{month}</code>\n"
            f"🏷️ <b>Categoría:</b> {html.escape(payload.category)}\n"
            f"💲 <b>Monto:</b> ${payload.amount:,.2f}\n"
            f"📝 {html.escape(desc)}"
        ),
        old_value=None, new_value=new_value,
    )
    return {"ok": True, "expense": _expense_out(row)}


@router.post("/expenses/{expense_id}/delete")
def anular_gasto(expense_id: UUID, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor = str(session.get("operator") or "Desconocido")
    ip = get_client_ip(request)
    key = str(session.get("sid") or f"{actor}:{ip}")
    blocked = _quota_or_429(key, actor, ip)
    if blocked:
        return blocked

    eid = str(expense_id)
    cur = select_records("expenses", filters={"id": eid}, limit=1)
    if not cur.get("ok"):
        return _err(503, f"No se pudo consultar el gasto: {cur.get('error')}")
    if not cur.get("data"):
        return _err(404, "Gasto no encontrado o ya anulado.")
    row = cur["data"][0]
    if get_closure(str(row.get("billing_month"))):
        return _err(409, "Ese mes ya está cerrado; no se pueden anular gastos.")

    now_iso = datetime.now(timezone.utc).isoformat()
    upd = update_record("expenses", eid, {"deleted_at": now_iso})  # Soft delete, jamás DELETE físico
    if not upd.get("ok") or not upd.get("data"):
        return _err(503, f"No se pudo anular el gasto: {upd.get('error')}")
    _consume_session_edit_quota(key)

    desc = str(row.get("description") or "")
    _record_audit_and_notify_telegram(
        actor_label=actor, actor_ip=ip, action_type="DELETE_EXPENSE", target_table="expenses",
        target_id=eid,
        summary_text=f"{actor} anuló gasto {row.get('category')} ${float(row.get('amount') or 0):,.2f}: {desc}",
        telegram_html=(
            "🗑️ <b>GASTO ANULADO — INTERNET MH</b>\n"
            f"👤 <b>Operador:</b> <code>{html.escape(actor)}</code>\n"
            f"🏷️ <b>Categoría:</b> {html.escape(str(row.get('category')))}\n"
            f"💲 <b>Monto:</b> ${float(row.get('amount') or 0):,.2f}\n"
            f"📝 {html.escape(desc)}"
        ),
        old_value={"deleted_at": None}, new_value={"deleted_at": now_iso},
    )
    return {"ok": True, "expense_id": eid}


@router.post("/close-month")
def cerrar_mes(payload: CloseMonthPayload, request: Request):
    session, err = _session_or_401(request)
    if err:
        return err
    actor = str(session.get("operator") or "Desconocido")
    if payload.month and not is_valid_month(payload.month):
        return _err(400, "Mes inválido. Usa el formato YYYY-MM.")
    res = close_month_and_rollover(payload.month, closed_by=f"Manual:{actor}", dry_run=payload.dry_run)
    if not res.get("ok"):
        return _err(400, str(res.get("error")))
    return res
