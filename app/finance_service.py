import logging
import os
from datetime import datetime
from typing import Any, Optional

import pytz

from app.billing_service import current_billing_month, ensure_current_month_payments, is_valid_month
from app.supabase_client import select_records, upsert_ignore_duplicates
from app.telegram_notifier import enviar_alerta_telegram

logger = logging.getLogger("isp_monitor.finance")

CATEGORIES = ("ENLACE_INTERNET", "MATERIAL", "MANTENIMIENTO", "OTROS")


def _f(v: Any) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def previous_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def list_expenses(billing_month: str) -> dict[str, Any]:
    res = select_records("expenses", filters={"billing_month": billing_month}, order_by="expense_date", ascending=False)
    return {"ok": res.get("ok", False), "data": res.get("data") or [], "error": res.get("error")}


def get_closure(billing_month: str) -> Optional[dict[str, Any]]:
    res = select_records("monthly_closures", filters={"billing_month": billing_month}, limit=1)
    if res.get("ok") and res.get("data"):
        return res["data"][0]
    return None


def _live_metrics(billing_month: str) -> dict[str, Any]:
    subs = select_records("subscribers", columns="id", filters={"status": "ACTIVO"})
    pays = select_records("monthly_payments", columns="subscriber_id,amount_due,amount_paid,is_paid", filters={"billing_month": billing_month})
    debt = select_records("v_subscriber_debt_summary", columns="subscriber_id,unpaid_months_count")
    exp = list_expenses(billing_month)
    for r in (subs, pays, debt, exp):
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error")}

    active_ids = {str(x["id"]) for x in subs["data"]}
    # Solo pagos de clientes ACTIVO vigentes (excluye suspendidos/baja/soft-deleted)
    rows = [p for p in pays["data"] if str(p.get("subscriber_id")) in active_ids]
    paid_rows = [p for p in rows if p.get("is_paid")]
    by_cat = {c: 0.0 for c in CATEGORIES}
    for e in exp["data"]:
        c = e.get("category") if e.get("category") in by_cat else "OTROS"
        by_cat[c] += _f(e.get("amount"))
    return {
        "ok": True,
        "active_subscribers": len(subs["data"]),
        "paid_count": len(paid_rows),
        "unpaid_count": len(rows) - len(paid_rows),
        "delinquent_count": sum(1 for d in debt["data"] if int(d.get("unpaid_months_count") or 0) > 0),
        "expected_income": round(sum(_f(p.get("amount_due")) for p in rows), 2),
        "collected_income": round(sum(_f(p.get("amount_paid")) for p in paid_rows), 2),
        "expenses_by_category": {k: round(v, 2) for k, v in by_cat.items()},
    }


def get_monthly_metrics(billing_month: Optional[str] = None, force_live: bool = False) -> dict[str, Any]:
    """Métricas del mes: en vivo, o tomadas de monthly_closures si el mes ya está cerrado."""
    month = billing_month or current_billing_month()
    if not is_valid_month(month):
        return {"ok": False, "error": "Mes inválido (YYYY-MM)"}

    closure = None if force_live else get_closure(month)
    if closure:
        other = _f(closure.get("other_expenses_cost"))
        data = {
            "ok": True,
            "source": "CIERRE",
            "closed": True,
            "active_subscribers": int(closure.get("total_active_subscribers") or 0),
            "paid_count": int(closure.get("paid_subscribers_count") or 0),
            "unpaid_count": int(closure.get("unpaid_subscribers_count") or 0),
            "delinquent_count": int(closure.get("delinquent_subscribers_count") or 0),
            "expected_income": _f(closure.get("expected_income")),
            "collected_income": _f(closure.get("collected_income")),
            "expenses_by_category": {
                "ENLACE_INTERNET": _f(closure.get("internet_links_cost")),
                "MATERIAL": _f(closure.get("material_cost")),
                "MANTENIMIENTO": 0.0,
                "OTROS": other,  # el cierre agrupa MANTENIMIENTO + OTROS
            },
            "total_expenses": _f(closure.get("total_expenses")),
        }
    else:
        if month == current_billing_month():
            ensure_current_month_payments(month)
        data = _live_metrics(month)
        if not data.get("ok"):
            return data
        data["source"] = "EN_VIVO"
        data["closed"] = False
        data["total_expenses"] = round(sum(data["expenses_by_category"].values()), 2)

    data["billing_month"] = month
    data["pending_balance"] = round(data["expected_income"] - data["collected_income"], 2)
    data["estimated_profit"] = round(data["expected_income"] - data["total_expenses"], 2)
    data["actual_profit"] = round(data["collected_income"] - data["total_expenses"], 2)
    data["result"] = "GANANCIA" if data["actual_profit"] > 0 else ("PERDIDA" if data["actual_profit"] < 0 else "EQUILIBRIO")
    return data


def get_history_series(limit: int = 12) -> list[dict[str, Any]]:
    res = select_records("monthly_closures", order_by="billing_month", ascending=False, limit=limit)
    series = {}
    for c in res.get("data") or []:
        collected, total = _f(c.get("collected_income")), _f(c.get("total_expenses"))
        series[str(c["billing_month"])] = {
            "month": str(c["billing_month"]),
            "collected": collected,
            "expenses": total,
            "net": round(collected - total, 2),
            "closed": True,
        }
    cur = current_billing_month()
    if cur not in series:
        m = get_monthly_metrics(cur)
        if m.get("ok"):
            series[cur] = {
                "month": cur,
                "collected": m["collected_income"],
                "expenses": m["total_expenses"],
                "net": m["actual_profit"],
                "closed": False,
            }
    return [series[k] for k in sorted(series)][-limit:]


def close_month_and_rollover(target_month: Optional[str] = None, closed_by: str = "APScheduler_Dia1", dry_run: bool = False) -> dict[str, Any]:
    """
    Consolida el mes (por defecto el mes anterior) en monthly_closures (idempotente) y
    genera los pagos pendientes del mes corriente sin tocar adeudos previos.
    """
    try:
        current = current_billing_month()
        month = target_month or previous_month(current)
        if not is_valid_month(month):
            return {"ok": False, "error": "Mes inválido (YYYY-MM)"}

        m = get_monthly_metrics(month, force_live=True)
        if not m.get("ok"):
            return {"ok": False, "error": m.get("error")}
        if dry_run:
            return {"ok": True, "dry_run": True, "metrics": m, "already_closed": get_closure(month) is not None}
        if month >= current:
            return {"ok": False, "error": "Solo se pueden cerrar meses ya terminados."}

        cat = m["expenses_by_category"]
        row = {
            "billing_month": month,
            "total_active_subscribers": m["active_subscribers"],
            "paid_subscribers_count": m["paid_count"],
            "unpaid_subscribers_count": m["unpaid_count"],
            "delinquent_subscribers_count": m["delinquent_count"],
            "expected_income": m["expected_income"],
            "collected_income": m["collected_income"],
            "internet_links_cost": cat["ENLACE_INTERNET"],
            "material_cost": cat["MATERIAL"],
            "other_expenses_cost": round(cat["MANTENIMIENTO"] + cat["OTROS"], 2),
            "total_expenses": m["total_expenses"],
            "net_profit": m["actual_profit"],
            "closed_by": closed_by,
        }
        existing = get_closure(month)
        inserted = False
        if existing is None:
            res = upsert_ignore_duplicates("monthly_closures", row, on_conflict="billing_month")
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error")}
            inserted = bool(res.get("data"))

        ens = ensure_current_month_payments(current)

        if inserted:
            icon = "📈" if m["actual_profit"] >= 0 else "📉"
            enviar_alerta_telegram(
                os.getenv("TELEGRAM_BOT_TOKEN", ""),
                os.getenv("TELEGRAM_CHAT_ID", ""),
                f"🗓️ <b>CIERRE MENSUAL {month} — INTERNET MH</b>\n"
                f"👥 Pagaron: <b>{m['paid_count']}</b> | No pagaron: <b>{m['unpaid_count']}</b> | Con adeudo: <b>{m['delinquent_count']}</b>\n"
                f"💵 Estimado: <b>${m['expected_income']:,.2f}</b> | Cobrado: <b>${m['collected_income']:,.2f}</b>\n"
                f"🧾 Gastos: <b>${m['total_expenses']:,.2f}</b>\n"
                f"{icon} <b>{'Ganancia' if m['actual_profit'] >= 0 else 'Pérdida'} neta: ${m['actual_profit']:,.2f}</b>\n"
                f"➡️ Pagos del mes {current} generados: {ens.get('created', 0)}",
            )
        logger.info("Cierre %s | insertado=%s pagos_nuevos=%s", month, inserted, ens.get("created"))
        return {"ok": True, "month": month, "inserted": inserted, "already_closed": not inserted, "new_payments": ens.get("created", 0), "metrics": m}
    except Exception as exc:  # nunca derribar el scheduler
        logger.error("Error en cierre mensual | %s: %s", exc.__class__.__name__, exc)
        return {"ok": False, "error": "Error interno en cierre mensual"}
