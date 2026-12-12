import logging
from typing import BinaryIO

import requests

logger = logging.getLogger("isp_monitor.telegram")

_PLACEHOLDER_TOKENS = ("tu_token_de_botfather", "tu_chat_id", "cambia_esto")


def _credenciales_validas(bot_token: str, chat_id: str) -> bool:
    token = (bot_token or "").strip()
    chat = str(chat_id or "").strip()
    if not token or not chat:
        return False
    if any(p in token or p in chat for p in _PLACEHOLDER_TOKENS):
        return False
    return True


def _redact_token(texto: str, bot_token: str) -> str:
    limpio = (bot_token or "").strip()
    if limpio and limpio in texto:
        return texto.replace(limpio, "***")
    return texto


def enviar_alerta_telegram(bot_token: str, chat_id: str, mensaje: str) -> bool:
    """Envía un mensaje HTML a Telegram sin propagar excepciones si falla la red."""
    if not _credenciales_validas(bot_token, chat_id):
        logger.warning("Telegram no configurado; se omite envío de alerta.")
        return False

    url_api = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    parametros = {
        "chat_id": str(chat_id).strip(),
        "text": mensaje,
        "parse_mode": "HTML",
    }

    try:
        respuesta = requests.post(url_api, json=parametros, timeout=10)
        if respuesta.status_code == 200:
            return True
        logger.error(
            "Telegram sendMessage devolvió HTTP %s | body=%s",
            respuesta.status_code,
            _redact_token(respuesta.text[:200], bot_token),
        )
        return False
    except Exception as exc:
        logger.error(
            "Fallo de red al enviar alerta a Telegram | error_type=%s detail=%s",
            exc.__class__.__name__,
            _redact_token(str(exc), bot_token),
        )
        return False


def enviar_confirmacion_telegram(
    bot_token: str,
    chat_id: str,
    mensaje: str,
    revert_token: str,
) -> bool:
    """
    Envía notificación de auditoría a Telegram con botones inline de confirmación humana
    y reversión (Regla 4 de AGENTS.md). Nunca lanza excepciones.
    """
    if not _credenciales_validas(bot_token, chat_id):
        logger.warning("Telegram no configurado; se omite envío de confirmación con reversión.")
        return False

    url_api = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    token_limpio = str(revert_token or "").strip()
    parametros = {
        "chat_id": str(chat_id).strip(),
        "text": mensaje,
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✅ Confirmar", "callback_data": f"confirm:{token_limpio}"},
                    {"text": "↩️ Revertir cambio", "callback_data": f"revert:{token_limpio}"},
                ]
            ]
        },
    }

    try:
        respuesta = requests.post(url_api, json=parametros, timeout=10)
        if respuesta.status_code == 200:
            return True
        logger.error(
            "Telegram sendMessage (confirmación) devolvió HTTP %s | body=%s",
            respuesta.status_code,
            _redact_token(respuesta.text[:200], bot_token),
        )
        return False
    except Exception as exc:
        logger.error(
            "Fallo de red al enviar confirmación a Telegram | error_type=%s detail=%s",
            exc.__class__.__name__,
            _redact_token(str(exc), bot_token),
        )
        return False


def enviar_documento_telegram(
    bot_token: str,
    chat_id: str,
    nombre_archivo: str,
    contenido_binario: BinaryIO | bytes,
    caption: str = "",
) -> bool:
    """Envía un archivo (.json.gz, etc.) por Telegram mediante sendDocument."""
    if not _credenciales_validas(bot_token, chat_id):
        logger.warning("Telegram no configurado; se omite envío de documento '%s'.", nombre_archivo)
        return False

    url_api = f"https://api.telegram.org/bot{bot_token.strip()}/sendDocument"
    datos = {
        "chat_id": str(chat_id).strip(),
        "parse_mode": "HTML",
    }
    if caption:
        datos["caption"] = caption[:1024]

    archivos = {
        "document": (nombre_archivo, contenido_binario, "application/gzip"),
    }

    try:
        respuesta = requests.post(url_api, data=datos, files=archivos, timeout=30)
        if respuesta.status_code == 200:
            logger.info("Documento '%s' enviado exitosamente a Telegram.", nombre_archivo)
            return True
        logger.error(
            "Telegram sendDocument devolvió HTTP %s | archivo=%s body=%s",
            respuesta.status_code,
            nombre_archivo,
            _redact_token(respuesta.text[:200], bot_token),
        )
        return False
    except Exception as exc:
        logger.error(
            "Fallo de red al enviar documento '%s' a Telegram | error_type=%s detail=%s",
            nombre_archivo,
            exc.__class__.__name__,
            _redact_token(str(exc), bot_token),
        )
        return False


def telegram_api_call(bot_token: str, method: str, params: dict, timeout: int = 15) -> dict | None:
    """Llamada genérica a la API de Bot de Telegram. Devuelve el JSON o None; nunca lanza."""
    token = (bot_token or "").strip()
    if not token or any(p in token for p in _PLACEHOLDER_TOKENS):
        return None
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=timeout
        )
        if resp.status_code != 200:
            logger.error(
                "Telegram %s devolvió HTTP %s | body=%s",
                method,
                resp.status_code,
                _redact_token(resp.text[:200], token),
            )
            return None
        return resp.json()
    except Exception as exc:
        logger.error(
            "Fallo de red en Telegram %s | error_type=%s detail=%s",
            method,
            exc.__class__.__name__,
            _redact_token(str(exc), token),
        )
        return None
