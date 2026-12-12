import logging
import re
import threading
import time
from typing import Any, Optional

from app.mikrotik_client import obtener_clientes_pppoe
from app.olt_scraper import obtener_datos_olt, obtener_potencias_olt
from app.supabase_client import (
    insert_record,
    select_records,
    update_record,
    upsert_ignore_duplicates,
)

logger = logging.getLogger("isp_monitor.sync")

DEFAULT_ZONE_NAME = "Sin Zona Asignada"
DEFAULT_ZONE_COLOR = "#6c757d"
DEFAULT_ZONE_DESCRIPTION = "ONUs recién detectadas pendientes de clasificar"

OLT_SNAPSHOT_TTL_SECONDS = 10.0
POTENCIAS_TTL_SECONDS = 15.0
MIN_FORCE_INTERVAL_SECONDS = 2.0
ROUTINE_SYNC_INTERVAL_SECONDS = 30.0

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_NUMERIC_PREFIX_RE = re.compile(r"^\s*\d+\s*[-_]+\s*")
_LEADING_NUMBER_RE = re.compile(r"^\s*(\d+)\s*[-_]")
_ANY_NUMBER_RE = re.compile(r"\d+")

# Candado compartido para evitar logins concurrentes en la interfaz web de la OLT
_olt_io_lock = threading.Lock()
_cache_lock = threading.Lock()
_sync_lock = threading.Lock()

_cached_olt_data: Any = None
_cached_mk_data: list[dict[str, Any]] = []
_cached_snapshot_ts: float = 0.0

_cached_potencias: dict[str, str] = {}
_cached_potencias_ts: float = 0.0

_last_routine_sync_ts: float = 0.0


def sanitize_color_hex(color: Optional[str]) -> str:
    raw = str(color or "").strip()
    if _HEX_COLOR_RE.match(raw):
        return raw
    return DEFAULT_ZONE_COLOR


def extract_clean_full_name(olt_description: Optional[str], onu_code: str = "") -> str:
    """
    Extrae un nombre inicial limpio a partir de olt_description quitando prefijos
    numéricos tipo '123-' o '045_'. Nunca devuelve cadena vacía.
    """
    raw = str(olt_description or "").strip()
    cleaned = _NUMERIC_PREFIX_RE.sub("", raw).strip()
    if cleaned:
        return cleaned
    if raw:
        return raw
    fallback = str(onu_code or "").strip()
    return fallback if fallback else "Suscriptor Sin Nombre"


def ensure_default_zone_id() -> Optional[str]:
    """
    Obtiene el UUID de la zona 'Sin Zona Asignada'. Si fue dada de baja por error la reactiva,
    y si aún no existe en la tabla zones la crea automáticamente.
    """
    res = select_records(
        "zones",
        columns="id,name,deleted_at",
        filters={"name": DEFAULT_ZONE_NAME},
        include_deleted=True,
        limit=1,
    )
    if not res.get("ok"):
        logger.warning("No se pudo consultar zona por defecto en Supabase: %s", res.get("error"))
        return None

    rows = res.get("data") or []
    if rows:
        zone = rows[0]
        zone_id = str(zone.get("id") or "")
        if zone.get("deleted_at") is not None and zone_id:
            update_record("zones", zone_id, {"deleted_at": None})
        return zone_id or None

    created = insert_record(
        "zones",
        {
            "name": DEFAULT_ZONE_NAME,
            "color_hex": DEFAULT_ZONE_COLOR,
            "description": DEFAULT_ZONE_DESCRIPTION,
        },
    )
    if created.get("ok") and created.get("data"):
        return str(created["data"][0].get("id") or "") or None

    return None


def match_olt_and_pppoe(
    datos_olt: list[dict[str, Any]],
    datos_mk: list[dict[str, Any]],
    existing_by_onu: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Optional[str]]]:
    """
    Cruza las ONUs de la OLT con las sesiones activas PPPoE de MikroTik:
    1) Coincidencia principal por prefijo numérico (ej. '123-Cliente' <-> '123-cliente').
    2) Coincidencia secundaria por pppoe_username previamente registrado en Supabase.
    Retorna (filas_olt_cruzadas, filas_fantasma_mk, mapa_pppoe_coincidente_por_onu).
    """
    existing_map = existing_by_onu or {}
    mk_usados: set[int] = set()
    matched_pppoe_by_onu: dict[str, Optional[str]] = {}
    olt_cruzadas: list[dict[str, Any]] = []

    mk_numbers: list[Optional[int]] = []
    for cliente in datos_mk:
        username = str(cliente.get("nombre_usuario") or "")
        match_mk = _ANY_NUMBER_RE.search(username)
        mk_numbers.append(int(match_mk.group()) if match_mk else None)

    for red in datos_olt:
        onu_code = str(red.get("id") or "").strip()
        descripcion = str(red.get("descripcion") or "").strip()

        match_olt = _LEADING_NUMBER_RE.match(descripcion)
        num_olt = int(match_olt.group(1)) if match_olt else None

        uptime_mk = "-"
        nombre_pppoe = "Desconocido"
        matched_username: Optional[str] = None

        if num_olt is not None:
            for idx, cliente in enumerate(datos_mk):
                if idx in mk_usados:
                    continue
                if mk_numbers[idx] is not None and mk_numbers[idx] == num_olt:
                    uptime_mk = str(cliente.get("tiempo_activo") or "-")
                    nombre_pppoe = str(cliente.get("nombre_usuario") or "Desconocido")
                    matched_username = nombre_pppoe if nombre_pppoe != "Desconocido" else None
                    mk_usados.add(idx)
                    break

        if matched_username is None and onu_code in existing_map:
            saved_pppoe = str(existing_map[onu_code].get("pppoe_username") or "").strip()
            if saved_pppoe:
                for idx, cliente in enumerate(datos_mk):
                    if idx in mk_usados:
                        continue
                    candidate = str(cliente.get("nombre_usuario") or "").strip()
                    if candidate and candidate.lower() == saved_pppoe.lower():
                        uptime_mk = str(cliente.get("tiempo_activo") or "-")
                        nombre_pppoe = candidate
                        matched_username = candidate
                        mk_usados.add(idx)
                        break

        if onu_code:
            matched_pppoe_by_onu[onu_code] = matched_username

        olt_cruzadas.append(
            {
                "id": onu_code,
                "status": str(red.get("status") or "Offline"),
                "descripcion": descripcion,
                "rx_power_onu": str(red.get("rx_power_onu") or "⏳ Cargando..."),
                "cliente_pppoe": nombre_pppoe,
                "tiempo_activo": uptime_mk,
            }
        )

    fantasmas_mk: list[dict[str, Any]] = []
    for idx, cliente in enumerate(datos_mk):
        if idx not in mk_usados:
            fantasmas_mk.append(
                {
                    "id": "NO EN OLT",
                    "status": "Fantasma",
                    "descripcion": "Revisar en MikroTik",
                    "rx_power_onu": "-",
                    "cliente_pppoe": str(cliente.get("nombre_usuario") or "Desconocido"),
                    "tiempo_activo": str(cliente.get("tiempo_activo") or "-"),
                }
            )

    return olt_cruzadas, fantasmas_mk, matched_pppoe_by_onu


def sync_olt_to_supabase(
    datos_olt: Any,
    matched_pppoe_by_onu: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, Any]:
    """
    Sincroniza de forma segura las ONUs detectadas hacia public.subscribers usando onu_code.
    REGLAS CRÍTICAS:
    - Si datos_olt está vacía o contiene error, NO elimina, NO aplica soft_delete ni desactiva nada.
    - Si una ONU ya existe en subscribers, actualiza ÚNICAMENTE olt_description y pppoe_username
      (solo si coincidió sesión PPPoE), respetando intactos full_name, phone, zone_id,
      billing_day, monthly_fee y status.
    - Si una ONU es nueva, la inserta con zone_id = 'Sin Zona Asignada' y full_name limpio.
    """
    if not isinstance(datos_olt, list) or len(datos_olt) == 0:
        logger.info(
            "Sincronización OLT -> Supabase omitida: OLT devolvió lista vacía o error "
            "(ningún registro fue eliminado ni desactivado)."
        )
        return {
            "ok": False,
            "skipped": True,
            "inserted": 0,
            "updated": 0,
            "reason": "olt_empty_or_error",
        }

    pppoe_map = matched_pppoe_by_onu or {}

    if not _sync_lock.acquire(blocking=False):
        return {
            "ok": True,
            "skipped": True,
            "inserted": 0,
            "updated": 0,
            "reason": "sync_in_progress",
        }

    try:
        existing_res = select_records(
            "subscribers",
            columns="id,onu_code,olt_description,pppoe_username,deleted_at",
            include_deleted=True,
        )
        if not existing_res.get("ok"):
            logger.warning(
                "No se pudo leer subscribers en Supabase para sincronizar: %s",
                existing_res.get("error"),
            )
            return {
                "ok": False,
                "skipped": False,
                "inserted": 0,
                "updated": 0,
                "error": existing_res.get("error"),
            }

        existing_by_onu: dict[str, dict[str, Any]] = {}
        for row in existing_res.get("data") or []:
            code = str(row.get("onu_code") or "").strip()
            if code:
                existing_by_onu[code] = row

        new_payloads: list[dict[str, Any]] = []
        updates_to_apply: list[tuple[str, dict[str, Any]]] = []
        seen_codes: set[str] = set()
        default_zone_id: Optional[str] = None

        for red in datos_olt:
            onu_code = str(red.get("id") or "").strip()
            if not onu_code or onu_code == "NO EN OLT" or onu_code in seen_codes:
                continue
            seen_codes.add(onu_code)

            olt_desc = str(red.get("descripcion") or "").strip()
            matched_pppoe = pppoe_map.get(onu_code)
            clean_pppoe = str(matched_pppoe).strip() if matched_pppoe else None
            if clean_pppoe == "Desconocido":
                clean_pppoe = None

            if onu_code not in existing_by_onu:
                if default_zone_id is None:
                    default_zone_id = ensure_default_zone_id()
                    if not default_zone_id:
                        logger.error(
                            "No se pudo obtener zone_id de '%s'; se pospone alta de ONUs nuevas.",
                            DEFAULT_ZONE_NAME,
                        )
                        continue

                new_payloads.append(
                    {
                        "onu_code": onu_code,
                        "olt_description": olt_desc,
                        "pppoe_username": clean_pppoe,
                        "full_name": extract_clean_full_name(olt_desc, onu_code),
                        "zone_id": default_zone_id,
                    }
                )
            else:
                existing = existing_by_onu[onu_code]
                # Regla crítica: SOLO actualizar olt_description y pppoe_username (si coincidió)
                changes: dict[str, Any] = {}
                prev_desc = str(existing.get("olt_description") or "")
                if olt_desc != prev_desc:
                    changes["olt_description"] = olt_desc

                if clean_pppoe and clean_pppoe != existing.get("pppoe_username"):
                    changes["pppoe_username"] = clean_pppoe

                if changes:
                    updates_to_apply.append((str(existing["id"]), changes))

        inserted_count = 0
        if new_payloads:
            ins_res = upsert_ignore_duplicates(
                "subscribers",
                new_payloads,
                on_conflict="onu_code",
            )
            if ins_res.get("ok"):
                inserted_count = len(ins_res.get("data") or new_payloads)

        updated_count = 0
        for sub_id, change_payload in updates_to_apply:
            upd_res = update_record("subscribers", sub_id, change_payload)
            if upd_res.get("ok"):
                updated_count += 1

        if inserted_count or updated_count:
            logger.info(
                "Sincronización OLT -> Supabase completada | nuevas=%d actualizadas=%d",
                inserted_count,
                updated_count,
            )

        return {
            "ok": True,
            "skipped": False,
            "inserted": inserted_count,
            "updated": updated_count,
        }
    except Exception as exc:
        logger.error(
            "Excepción controlada en sync_olt_to_supabase | error_type=%s detail=%s",
            exc.__class__.__name__,
            exc,
        )
        return {
            "ok": False,
            "skipped": False,
            "inserted": 0,
            "updated": 0,
            "error": str(exc),
        }
    finally:
        _sync_lock.release()


def _schedule_background_sync(
    datos_olt: list[dict[str, Any]],
    matched_pppoe_by_onu: dict[str, Optional[str]],
) -> None:
    global _last_routine_sync_ts
    _last_routine_sync_ts = time.monotonic()
    worker = threading.Thread(
        target=sync_olt_to_supabase,
        args=(list(datos_olt), dict(matched_pppoe_by_onu)),
        name="mh-olt-supabase-sync",
        daemon=True,
    )
    worker.start()


def _load_supabase_context() -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    set[str],
    bool,
]:
    """
    Carga zonas activas y suscriptores desde Supabase para enriquecer la tabla técnica.
    Retorna (zones_by_id, active_subscribers_by_onu, all_known_onu_codes, db_ok).
    """
    zones_res = select_records("zones", columns="id,name,color_hex,description", order_by="name")
    subs_res = select_records(
        "subscribers",
        columns="id,onu_code,olt_description,pppoe_username,full_name,zone_id,status,deleted_at",
        include_deleted=True,
        order_by="onu_code",
    )

    db_ok = bool(zones_res.get("ok") and subs_res.get("ok"))
    zones_by_id: dict[str, dict[str, Any]] = {}
    for z in zones_res.get("data") or []:
        zid = str(z.get("id") or "")
        if zid:
            zones_by_id[zid] = {
                "id": zid,
                "name": str(z.get("name") or DEFAULT_ZONE_NAME),
                "color_hex": sanitize_color_hex(z.get("color_hex")),
                "description": z.get("description"),
            }

    subs_by_onu: dict[str, dict[str, Any]] = {}
    all_known_onu_codes: set[str] = set()
    for s in subs_res.get("data") or []:
        code = str(s.get("onu_code") or "").strip()
        if not code:
            continue
        all_known_onu_codes.add(code)
        if s.get("deleted_at") is None:
            subs_by_onu[code] = s

    return zones_by_id, subs_by_onu, all_known_onu_codes, db_ok


def _fetch_hardware_snapshot(
    ip_olt: str,
    user_olt: str,
    pass_olt: str,
    ip_mk: str,
    user_mk: str,
    pass_mk: str,
    force_refresh: bool = False,
) -> tuple[Any, list[dict[str, Any]]]:
    """
    Obtiene datos de OLT y MikroTik con caché corto (10s) y candado de sesión
    para no saturar la interfaz web de la OLT ante consultas simultáneas.
    """
    global _cached_olt_data, _cached_mk_data, _cached_snapshot_ts

    now = time.monotonic()
    ttl = MIN_FORCE_INTERVAL_SECONDS if force_refresh else OLT_SNAPSHOT_TTL_SECONDS

    with _cache_lock:
        if _cached_olt_data is not None and (now - _cached_snapshot_ts) < ttl:
            return _cached_olt_data, list(_cached_mk_data)

    with _olt_io_lock:
        now_after_lock = time.monotonic()
        with _cache_lock:
            if _cached_olt_data is not None and (now_after_lock - _cached_snapshot_ts) < ttl:
                return _cached_olt_data, list(_cached_mk_data)

        datos_olt = obtener_datos_olt(ip_olt, user_olt, pass_olt)
        datos_mk = obtener_clientes_pppoe(ip_mk, user_mk, pass_mk)

        with _cache_lock:
            _cached_olt_data = datos_olt
            _cached_mk_data = list(datos_mk) if isinstance(datos_mk, list) else []
            _cached_snapshot_ts = time.monotonic()
            return _cached_olt_data, list(_cached_mk_data)


def obtener_potencias_cacheadas(
    ip_olt: str,
    user_olt: str,
    pass_olt: str,
    force_refresh: bool = False,
) -> dict[str, str]:
    """
    Consulta potencias ópticas RX de la OLT con caché corto (15s) y candado compartido
    para evitar colisiones de sesión con /api/redes.
    """
    global _cached_potencias, _cached_potencias_ts

    now = time.monotonic()
    ttl = MIN_FORCE_INTERVAL_SECONDS if force_refresh else POTENCIAS_TTL_SECONDS

    with _cache_lock:
        if _cached_potencias and (now - _cached_potencias_ts) < ttl:
            return dict(_cached_potencias)

    with _olt_io_lock:
        now_after_lock = time.monotonic()
        with _cache_lock:
            if _cached_potencias and (now_after_lock - _cached_potencias_ts) < ttl:
                return dict(_cached_potencias)

        potencias = obtener_potencias_olt(ip_olt, user_olt, pass_olt)
        if isinstance(potencias, dict) and potencias:
            with _cache_lock:
                _cached_potencias = dict(potencias)
                _cached_potencias_ts = time.monotonic()
                return dict(_cached_potencias)

    return potencias if isinstance(potencias, dict) else {}


def obtener_redes_sincronizadas(
    ip_olt: str,
    user_olt: str,
    pass_olt: str,
    ip_mk: str,
    user_mk: str,
    pass_mk: str,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Orquesta la consulta de OLT + MikroTik, sincroniza de forma segura con Supabase
    y devuelve la lista enriquecida con información de zona y suscriptor.
    """
    datos_olt, datos_mk = _fetch_hardware_snapshot(
        ip_olt=ip_olt,
        user_olt=user_olt,
        pass_olt=pass_olt,
        ip_mk=ip_mk,
        user_mk=user_mk,
        pass_mk=pass_mk,
        force_refresh=force_refresh,
    )

    zones_by_id, subs_by_onu, all_known_onu_codes, db_ok = _load_supabase_context()

    olt_has_error = isinstance(datos_olt, dict) and "error" in datos_olt
    olt_is_empty = isinstance(datos_olt, list) and len(datos_olt) == 0

    # Caso 1: OLT falló o devolvió lista vacía (nunca borramos ni desactivamos en Supabase)
    if olt_has_error or olt_is_empty:
        if olt_has_error and not subs_by_onu and not datos_mk:
            return {
                "ok": False,
                "status_code": 500,
                "mensaje": str(datos_olt.get("error") or "No se pudo conectar a la OLT"),
            }

        # Respaldo operativo: si ya existen suscriptores en Supabase, los mostramos con su zona
        fallback_olt_rows: list[dict[str, Any]] = []
        for onu_code, sub in subs_by_onu.items():
            fallback_olt_rows.append(
                {
                    "id": onu_code,
                    "status": "Offline",
                    "descripcion": str(sub.get("olt_description") or sub.get("full_name") or onu_code),
                    "rx_power_onu": "-",
                }
            )

        olt_cruzadas, fantasmas_mk, _ = match_olt_and_pppoe(
            fallback_olt_rows,
            datos_mk,
            existing_by_onu=subs_by_onu,
        )

        # Si el cliente tiene sesión PPPoE activa aunque la OLT no haya respondido lectura web
        for row in olt_cruzadas:
            if row.get("cliente_pppoe") and row["cliente_pppoe"] != "Desconocido":
                row["status"] = "Online"

        enriched = _enrich_rows_with_zones(olt_cruzadas + fantasmas_mk, subs_by_onu, zones_by_id, db_ok)
        warning_msg = (
            str(datos_olt.get("error"))
            if olt_has_error
            else "La OLT no devolvió ONUs en esta consulta (sesión ocupada o credenciales OLT). "
            "Ningún registro fue eliminado en Supabase."
        )
        return {
            "ok": True,
            "status_code": 200,
            "datos": enriched,
            "olt_warning": warning_msg,
        }

    # Caso 2: Lectura normal desde la OLT con ONUs detectadas
    olt_cruzadas, fantasmas_mk, matched_pppoe_by_onu = match_olt_and_pppoe(
        datos_olt,
        datos_mk,
        existing_by_onu=subs_by_onu,
    )

    if db_ok:
        has_new_onus = any(
            str(r.get("id") or "").strip() not in all_known_onu_codes
            for r in datos_olt
            if str(r.get("id") or "").strip()
        )
        now = time.monotonic()

        if has_new_onus:
            # Sincronizamos de inmediato para que las ONUs nuevas tengan subscriber_id y zona desde la primera carga
            sync_olt_to_supabase(datos_olt, matched_pppoe_by_onu)
            zones_by_id, subs_by_onu, all_known_onu_codes, db_ok = _load_supabase_context()
        elif (now - _last_routine_sync_ts) >= ROUTINE_SYNC_INTERVAL_SECONDS:
            needs_update = False
            for r in datos_olt:
                code = str(r.get("id") or "").strip()
                existing = subs_by_onu.get(code)
                if not existing:
                    continue
                desc = str(r.get("descripcion") or "").strip()
                matched_user = matched_pppoe_by_onu.get(code)
                if desc != str(existing.get("olt_description") or "") or (
                    matched_user and matched_user != existing.get("pppoe_username")
                ):
                    needs_update = True
                    break
            if needs_update:
                _schedule_background_sync(datos_olt, matched_pppoe_by_onu)

    enriched = _enrich_rows_with_zones(olt_cruzadas + fantasmas_mk, subs_by_onu, zones_by_id, db_ok)
    return {
        "ok": True,
        "status_code": 200,
        "datos": enriched,
        "olt_warning": None,
    }


def _enrich_rows_with_zones(
    rows: list[dict[str, Any]],
    subs_by_onu: dict[str, dict[str, Any]],
    zones_by_id: dict[str, dict[str, Any]],
    db_ok: bool,
) -> list[dict[str, Any]]:
    with _cache_lock:
        potencias_snapshot = dict(_cached_potencias) if _cached_potencias else {}

    enriched: list[dict[str, Any]] = []
    for item in rows:
        onu_code = str(item.get("id") or "").strip()
        sub = subs_by_onu.get(onu_code) if onu_code and onu_code != "NO EN OLT" else None

        rx_val = str(item.get("rx_power_onu") or "⏳ Cargando...")
        if rx_val == "⏳ Cargando..." and onu_code in potencias_snapshot:
            rx_val = potencias_snapshot[onu_code]

        if sub:
            zone_id = str(sub.get("zone_id") or "")
            zone = zones_by_id.get(zone_id)
            zone_name = zone["name"] if zone else DEFAULT_ZONE_NAME
            zone_color = zone["color_hex"] if zone else DEFAULT_ZONE_COLOR
            subscriber_id: Optional[str] = str(sub.get("id") or "") or None
            full_name = str(sub.get("full_name") or extract_clean_full_name(item.get("descripcion"), onu_code))
            sub_status: Optional[str] = str(sub.get("status") or "ACTIVO")
            # Si actualmente no hay sesión PPPoE activa pero existe pppoe_username histórico, lo conservamos como referencia opcional
            saved_pppoe = str(sub.get("pppoe_username") or "").strip()
        elif onu_code == "NO EN OLT":
            zone_id = ""
            zone_name = "Solo MikroTik"
            zone_color = "#fd7e14"
            subscriber_id = None
            full_name = str(item.get("cliente_pppoe") or "Sesión Fantasma")
            sub_status = None
            saved_pppoe = ""
        else:
            zone_id = ""
            zone_name = DEFAULT_ZONE_NAME if db_ok else "BD sin conexión"
            zone_color = DEFAULT_ZONE_COLOR
            subscriber_id = None
            full_name = extract_clean_full_name(item.get("descripcion"), onu_code)
            sub_status = None
            saved_pppoe = ""

        enriched.append(
            {
                "id": onu_code,
                "status": str(item.get("status") or "Offline"),
                "descripcion": str(item.get("descripcion") or ""),
                "full_name": full_name,
                "rx_power_onu": rx_val,
                "cliente_pppoe": str(item.get("cliente_pppoe") or "Desconocido"),
                "saved_pppoe_username": saved_pppoe,
                "tiempo_activo": str(item.get("tiempo_activo") or "-"),
                "subscriber_id": subscriber_id,
                "subscriber_status": sub_status,
                "zone_id": zone_id or None,
                "zone_name": zone_name,
                "zone_color": zone_color,
            }
        )

    return enriched
