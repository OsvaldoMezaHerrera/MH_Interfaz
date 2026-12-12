import logging
import re
from datetime import datetime
from typing import Any

import pytz
import os

from app.supabase_client import select_records, upsert_ignore_duplicates

logger = logging.getLogger("isp_monitor.billing")

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def current_billing_month() -> str:
    """Mes corriente YYYY-MM en la zona horaria de la aplicación."""
    try:
        tz = pytz.timezone(os.getenv("APP_TIMEZONE", "America/Mexico_City"))
    except Exception:
        tz = pytz.UTC
    return datetime.now(tz).strftime("%Y-%m")


def is_valid_month(value: str) -> bool:
    return bool(MONTH_RE.match(value or ""))


def ensure_current_month_payments(billing_month: str) -> dict[str, Any]:
    """
    Garantiza un registro en monthly_payments para cada suscriptor ACTIVO (no borrado)
    en el mes indicado. Idempotente: ON CONFLICT (subscriber_id, billing_month) DO NOTHING.
    """
    if not is_valid_month(billing_month):
        return {"ok": False, "created": 0, "error": "Formato de mes inválido (YYYY-MM)"}

    subs = select_records(
        "subscribers",
        columns="id,monthly_fee",
        filters={"status": "ACTIVO"},
    )
    if not subs.get("ok"):
        return {"ok": False, "created": 0, "error": subs.get("error")}

    rows = [
        {
            "subscriber_id": str(s["id"]),
            "billing_month": billing_month,
            "amount_due": float(s.get("monthly_fee") or 0),
            "is_paid": False,
        }
        for s in subs.get("data") or []
    ]
    if not rows:
        return {"ok": True, "created": 0, "error": None}

    created = 0
    for i in range(0, len(rows), 200):
        res = upsert_ignore_duplicates(
            "monthly_payments", rows[i : i + 200], on_conflict="subscriber_id,billing_month"
        )
        if not res.get("ok"):
            return {"ok": False, "created": created, "error": res.get("error")}
        created += len(res.get("data") or [])
    if created:
        logger.info("Pagos generados para %s: %d nuevos", billing_month, created)
    return {"ok": True, "created": created, "error": None}
