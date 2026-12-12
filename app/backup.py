from datetime import datetime, timezone
import gzip
import html
import io
import json
import logging
import os
from typing import Any, Optional

from dotenv import load_dotenv

from app.supabase_client import fetch_all_table_rows
from app.telegram_notifier import enviar_alerta_telegram, enviar_documento_telegram

load_dotenv()

logger = logging.getLogger("isp_monitor.backup")

BACKUP_TABLES = (
    "zones",
    "subscribers",
    "monthly_payments",
    "expenses",
    "monthly_closures",
)


def generar_respaldo_comprimido() -> tuple[str, bytes, dict[str, int], dict[str, str]]:
    """
    Exporta las tablas operativas y financieras desde Supabase y genera en memoria
    un archivo .json.gz (evitando escrituras innecesarias en la USB del RB5009).
    Retorna (nombre_archivo, bytes_gzip, conteos_por_tabla, errores_por_tabla).
    """
    ahora_utc = datetime.now(timezone.utc)
    fecha_str = ahora_utc.strftime("%Y-%m-%d")
    nombre_archivo = f"respaldo_internet_mh_{fecha_str}.json.gz"

    tablas_exportadas: dict[str, list[dict[str, Any]]] = {}
    conteos: dict[str, int] = {}
    errores: dict[str, str] = {}

    for tabla in BACKUP_TABLES:
        resultado = fetch_all_table_rows(tabla)
        if resultado.get("ok"):
            filas = resultado.get("data", [])
            tablas_exportadas[tabla] = filas
            conteos[tabla] = len(filas)
        else:
            err = str(resultado.get("error") or "Error desconocido")
            tablas_exportadas[tabla] = []
            conteos[tabla] = 0
            errores[tabla] = err

    payload = {
        "project": "INTERNET MH",
        "generated_at_utc": ahora_utc.isoformat(),
        "tables": tablas_exportadas,
        "row_counts": conteos,
        "errors": errores,
    }

    json_bytes = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")

    buffer_gz = io.BytesIO()
    with gzip.GzipFile(filename=f"respaldo_internet_mh_{fecha_str}.json", mode="wb", fileobj=buffer_gz) as gz:
        gz.write(json_bytes)

    return nombre_archivo, buffer_gz.getvalue(), conteos, errores


def ejecutar_respaldo_diario(
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> bool:
    """
    Tarea programada (03:00 AM): genera el respaldo .json.gz de Supabase y lo envía
    como documento al chat administrativo de Telegram. Nunca lanza excepciones.
    """
    token = bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")
    destino = chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")

    logger.info("Iniciando tarea de respaldo diario automático de Supabase...")

    try:
        nombre_archivo, contenido_gz, conteos, errores = generar_respaldo_comprimido()

        if len(errores) == len(BACKUP_TABLES):
            detalle_err = next(iter(errores.values()), "Sin conexión a Supabase")
            logger.error(
                "Respaldo diario abortado: no se pudo exportar ninguna tabla | detail=%s",
                detalle_err,
            )
            enviar_alerta_telegram(
                token,
                destino,
                (
                    "⚠️ <b>RESPALDO DIARIO FALLIDO — INTERNET MH</b>\n"
                    f"No se pudieron consultar las tablas en Supabase: "
                    f"<code>{html.escape(detalle_err)}</code>"
                ),
            )
            return False

        resumen_filas = "\n".join(
            f"• <code>{tabla}</code>: <b>{conteos.get(tabla, 0)}</b> registros"
            for tabla in BACKUP_TABLES
        )
        tam_kb = round(len(contenido_gz) / 1024, 1)
        aviso_parcial = ""
        if errores:
            tablas_err = ", ".join(errores.keys())
            aviso_parcial = f"\n⚠️ <b>Tablas con error:</b> <code>{html.escape(tablas_err)}</code>"

        caption = (
            "📦 <b>Respaldo Diario Automático — INTERNET MH</b>\n"
            f"🗜️ Tamaño: <b>{tam_kb} KB</b> (.json.gz)\n"
            f"{resumen_filas}"
            f"{aviso_parcial}"
        )

        enviado = enviar_documento_telegram(
            bot_token=token,
            chat_id=destino,
            nombre_archivo=nombre_archivo,
            contenido_binario=io.BytesIO(contenido_gz),
            caption=caption,
        )
        if enviado:
            logger.info(
                "Respaldo diario completado y enviado a Telegram | archivo=%s size_kb=%s counts=%s",
                nombre_archivo,
                tam_kb,
                conteos,
            )
        else:
            logger.warning("Respaldo diario generado pero no pudo enviarse a Telegram.")
        return enviado
    except Exception as exc:
        logger.error(
            "Excepción no controlada durante respaldo diario | error_type=%s detail=%s",
            exc.__class__.__name__,
            exc,
        )
        return False
