"""
Trabajador ligero (APScheduler, cada 10 s) que procesa los clics de los botones
inline '✅ Confirmar' / '↩️ Revertir cambio' vía getUpdates (Regla 4 de AGENTS.md).
"""
import html
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from app.supabase_client import select_records, update_record
from app.telegram_notifier import telegram_api_call

logger = logging.getLogger("isp_monitor.telegram_worker")

# Offset persistente en memoria (se pierde al reiniciar; el procesamiento es idempotente).
_update_offset: Optional[int] = None
_poll_lock = threading.Lock()

# Campos que es seguro restaurar por tabla.
_REVERTIBLE = {
    "UPDATE_SUBSCRIBER": ("subscribers", {"full_name", "phone", "address_notes", "billing_day", "monthly_fee", "status"}),
    "UPDATE_SUBSCRIBER_ZONE": ("subscribers", {"zone_id"}),
    "DELETE_EXPENSE": ("expenses", {"deleted_at"}),
    "TOGGLE_PAYMENT": ("monthly_payments", {"is_paid", "amount_paid", "payment_method", "paid_at", "updated_by"}),
}


def _answer(bot_token: str, callback_id: str, text: str) -> None:
    telegram_api_call(
        bot_token,
        "answerCallbackQuery",
        {"callback_query_id": callback_id, "text": text[:200]},
    )


def _finalize_message(bot_token: str, cb: dict[str, Any], note: str) -> None:
    """Quita los botones y agrega el resultado al chat."""
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    if chat_id is None or message_id is None:
        return
    telegram_api_call(
        bot_token,
        "editMessageReplyMarkup",
        {"chat_id": chat_id, "message_id": message_id, "reply_markup": {"inline_keyboard": []}},
    )
    telegram_api_call(
        bot_token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": note,
            "parse_mode": "HTML",
            "reply_to_message_id": message_id,
        },
    )


def _find_audit(token: str) -> Optional[dict[str, Any]]:
    res = select_records("audit_logs", filters={"revert_token": token}, limit=1)
    if res.get("ok") and res.get("data"):
        return res["data"][0]
    return None


def _handle_callback(bot_token: str, allowed_chat: str, cb: dict[str, Any]) -> None:
    cb_id = str(cb.get("id") or "")
    data = str(cb.get("data") or "")
    chat_id = str(((cb.get("message") or {}).get("chat") or {}).get("id") or "")
    if allowed_chat and chat_id != allowed_chat:
        logger.warning("Callback ignorado: chat no autorizado")
        _answer(bot_token, cb_id, "Chat no autorizado.")
        return

    action, _, token = data.partition(":")
    if action not in ("confirm", "revert") or not token:
        _answer(bot_token, cb_id, "Acción desconocida.")
        return

    audit = _find_audit(token)
    if not audit:
        _answer(bot_token, cb_id, "Registro de auditoría no encontrado.")
        return

    audit_id = audit["id"]
    status = audit.get("telegram_status")

    if status == "REVERTIDO":
        _answer(bot_token, cb_id, "Este cambio ya fue revertido.")
        _finalize_message(bot_token, cb, "ℹ️ Este cambio ya estaba revertido.")
        return

    if action == "confirm":
        if status == "CONFIRMADO":
            _answer(bot_token, cb_id, "Ya estaba confirmado.")
            return
        res = update_record("audit_logs", audit_id, {"telegram_status": "CONFIRMADO"})
        if not res.get("ok"):
            _answer(bot_token, cb_id, "Error al confirmar; reintenta.")
            return
        _answer(bot_token, cb_id, "Cambio confirmado ✅")
        _finalize_message(bot_token, cb, "✅ <b>Cambio confirmado.</b>")
        return

    # --- revert ---
    action_type = str(audit.get("action_type"))
    if action_type in ("CREATE_EXPENSE", "CREATE_SUBSCRIBER"):
        # Revertir un alta (gasto o cliente) = soft delete (nunca DELETE físico)
        spec = ("expenses" if action_type == "CREATE_EXPENSE" else "subscribers", {"deleted_at"})
        old_value = {"deleted_at": datetime.now(timezone.utc).isoformat()}
    else:
        spec = _REVERTIBLE.get(action_type)
        old_value = audit.get("old_value")
    if not spec or not isinstance(old_value, dict):
        _answer(bot_token, cb_id, "Este tipo de cambio no es reversible.")
        return
    table, allowed_fields = spec
    restore = {k: v for k, v in old_value.items() if k in allowed_fields}
    if not restore:
        _answer(bot_token, cb_id, "Sin datos previos para restaurar.")
        return

    res = update_record(table, audit["target_id"], restore)
    if not res.get("ok") or not res.get("data"):
        _answer(bot_token, cb_id, "No se pudo revertir; reintenta.")
        logger.error("Reversión fallida | audit_id=%s error=%s", audit_id, res.get("error"))
        return

    update_record(
        "audit_logs",
        audit_id,
        {"telegram_status": "REVERTIDO", "reverted_at": datetime.now(timezone.utc).isoformat()},
    )
    _answer(bot_token, cb_id, "Cambio revertido ↩️")
    _finalize_message(
        bot_token,
        cb,
        f"↩️ <b>Cambio revertido.</b> Se restauró el valor anterior.\n"
        f"<i>{html.escape(str(audit.get('summary_text') or '')[:300])}</i>",
    )
    logger.info("Cambio revertido desde Telegram | audit_id=%s table=%s", audit_id, table)


def procesar_actualizaciones_telegram() -> None:
    """Tarea APScheduler: nunca lanza excepciones."""
    global _update_offset
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = str(os.getenv("TELEGRAM_CHAT_ID", "")).strip()
    if not bot_token:
        return
    if not _poll_lock.acquire(blocking=False):
        return
    try:
        params: dict[str, Any] = {"timeout": 0, "allowed_updates": ["callback_query"]}
        if _update_offset is not None:
            params["offset"] = _update_offset
        result = telegram_api_call(bot_token, "getUpdates", params)
        if not result or not result.get("ok"):
            return
        for upd in result.get("result") or []:
            _update_offset = int(upd["update_id"]) + 1
            cb = upd.get("callback_query")
            if not cb:
                continue
            try:
                _handle_callback(bot_token, chat_id, cb)
            except Exception as exc:
                logger.error("Error procesando callback | %s: %s", exc.__class__.__name__, exc)
    except Exception as exc:
        logger.error("Error en worker de Telegram | %s: %s", exc.__class__.__name__, exc)
    finally:
        _poll_lock.release()
