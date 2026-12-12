import logging
import re
import threading
from typing import Optional

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger("isp_monitor.olt")

# La interfaz web de la OLT admite pocas sesiones simultáneas: serializamos
# todas las consultas y cerramos sesión (logout) siempre al terminar.
_olt_session_lock = threading.RLock()

_BUSY_HINTS = ("already", "busy", "occupied", "max", "too many", "otro usuario", "en uso", "ocupad", "logged")
_BADCRED_HINTS = ("invalid", "incorrect", "wrong", "fail", "error", "incorrecto", "inválid", "invalid")
_PON_OPTION_RE = re.compile(r"^\s*(?:GPON\s*0/\d+/)?PON\s*\d+\s*$", re.IGNORECASE)


def _es_pagina_login(html: str) -> bool:
    """True si la respuesta es el formulario de login (sesión no válida)."""
    try:
        soup = BeautifulSoup(html or "", "lxml")
    except Exception:
        return False
    return soup.find("input", attrs={"type": re.compile("^password$", re.I)}) is not None


def _motivo_login_rechazado(html: str) -> str:
    """Deduce un motivo legible a partir del HTML devuelto tras el POST de login."""
    soup = BeautifulSoup(html or "", "lxml")
    for t in soup(["script", "style"]):
        t.decompose()
    texto = " ".join(soup.get_text(" ", strip=True).split())
    # Sin echo de campos del formulario: solo texto visible, recortado.
    extracto = texto[:160]
    bajo = texto.lower()
    if any(h in bajo for h in _BUSY_HINTS):
        causa = "sesión web de la OLT ocupada / usuario ya conectado"
    elif any(h in bajo for h in _BADCRED_HINTS):
        causa = "credenciales rechazadas por la OLT"
    else:
        causa = "la OLT devolvió el formulario de login (credenciales incorrectas o sesión web ocupada)"
    return f"{causa} | texto visible: '{extracto}'"


def _cerrar_sesion(sesion: Optional[requests.Session], url_base: Optional[str]) -> None:
    """Logout best-effort para liberar la sesión web de la OLT y cierre del socket."""
    if sesion is None:
        return
    try:
        if url_base:
            sesion.get(f"{url_base}/action/logout.html", timeout=5)
    except Exception as exc:
        logger.debug("Logout OLT no confirmado: %s", exc)
    finally:
        sesion.close()


# --- FUNCIÓN DE LOGIN ---
def _login_olt(ip_olt, usuario, password):
    url_base = f"https://{ip_olt}"
    sesion = requests.Session()
    sesion.verify = False
    sesion.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Referer": f"{url_base}/action/login.html",
        }
    )
    # El formulario de login.html envía POST a /action/main.html con user, pass y who=100
    datos_login = {"user": usuario, "pass": password, "who": "100"}
    try:
        r = sesion.post(f"{url_base}/action/main.html", data=datos_login, timeout=10)
        if r.status_code != 200:
            logger.warning("Login OLT devolvió HTTP %s en %s", r.status_code, ip_olt)
        elif _es_pagina_login(r.text):
            logger.error(
                "Login OLT rechazado en %s (usuario '%s'): %s",
                ip_olt,
                usuario,
                _motivo_login_rechazado(r.text),
            )
        else:
            return sesion, url_base
    except requests.exceptions.Timeout:
        logger.error("Timeout al conectar con OLT (%s)", ip_olt)
    except Exception as exc:
        logger.error("Error de red al conectar con OLT (%s): %s", ip_olt, exc)
    sesion.close()
    return None, None


def _get_pagina(sesion, url, params=None):
    """GET que valida que no se haya caído la sesión (devuelve soup o None)."""
    resp = sesion.get(url, params=params, timeout=10)
    if resp.status_code != 200:
        logger.warning("OLT devolvió HTTP %s en %s", resp.status_code, url)
        return None
    if _es_pagina_login(resp.text):
        logger.error("La OLT cerró la sesión web (se devolvió el login) al pedir %s", url)
        return None
    return BeautifulSoup(resp.text, "lxml")


def _descubrir_puertos_pon(soup):
    """
    Devuelve (nombre_param, [valores]) del <select> de puertos PON si existe.
    Compatible con PON1 único: si no hay select, devuelve ('Port_ID', ['PON1']).
    """
    if soup is not None:
        for select in soup.find_all("select"):
            opciones = select.find_all("option")
            if opciones and all(_PON_OPTION_RE.match(o.text or "") or _PON_OPTION_RE.match(o.get("value") or "") for o in opciones):
                nombre = select.get("name") or "Port_ID"
                valores = [(o.get("value") or o.text).strip() for o in opciones]
                valores = [v for v in valores if v]
                if valores:
                    return nombre, valores
    return "Port_ID", ["PON1"]


def _extraer_onus(soup, destino: dict):
    for fila in soup.find_all("tr"):
        columnas = fila.find_all("td")
        if len(columnas) >= 3:
            onu_id = columnas[0].text.strip()
            if onu_id.startswith("GPON") and onu_id not in destino:
                destino[onu_id] = {
                    "id": onu_id,
                    "status": columnas[1].text.strip(),
                    "descripcion": columnas[2].text.strip(),
                    "rx_power_onu": "⏳ Cargando...",
                }


# --- FASE 1: LISTA BASE ---
def obtener_datos_olt(ip_olt, usuario, password):
    with _olt_session_lock:
        sesion, url_base = _login_olt(ip_olt, usuario, password)
        if not sesion:
            return {"error": "No se pudo conectar a la OLT (login rechazado o sin respuesta; ver logs)"}

        try:
            url = f"{url_base}/action/onuauthinfo.html"
            soup = _get_pagina(sesion, url)
            if soup is None:
                return {"error": "No se pudo cargar la lista de ONUs"}

            onus: dict = {}
            _extraer_onus(soup, onus)

            nombre_puerto, puertos = _descubrir_puertos_pon(soup)
            if len(puertos) > 1:
                logger.info("OLT con múltiples puertos PON detectados: %s", ", ".join(puertos))
            # La página por defecto ya corresponde al primer puerto (PON1).
            for puerto in puertos[1:]:
                soup_p = _get_pagina(sesion, url, params={nombre_puerto: puerto})
                if soup_p is None:
                    logger.warning("No se pudo leer el puerto %s de la OLT", puerto)
                    continue
                _extraer_onus(soup_p, onus)

            return list(onus.values())
        except Exception as exc:
            logger.error("Error leyendo lista de ONUs en OLT (%s): %s", ip_olt, exc)
            return {"error": f"Fallo al consultar ONUs en OLT: {exc.__class__.__name__}"}
        finally:
            _cerrar_sesion(sesion, url_base)


# --- FASE 2: POTENCIAS INTELIGENTES ---
def obtener_potencias_olt(ip_olt, usuario, password):
    potencias = {}
    with _olt_session_lock:
        sesion, url_base = _login_olt(ip_olt, usuario, password)
        if not sesion:
            return potencias

        try:
            url = f"{url_base}/action/pononuopticalinfo.html"

            def extraer_de_sopa(sopa):
                for fila in sopa.find_all("tr"):
                    cols = fila.find_all("td")
                    if len(cols) >= 3:
                        o_id = cols[0].text.strip()
                        if o_id.startswith("GPON"):
                            potencias[o_id] = cols[2].text.strip()

            soup_base = _get_pagina(sesion, url)
            if soup_base is None:
                return potencias
            nombre_puerto, puertos = _descubrir_puertos_pon(soup_base)

            for idx, puerto in enumerate(puertos):
                soup_puerto = soup_base if idx == 0 else _get_pagina(sesion, url, params={nombre_puerto: puerto})
                if soup_puerto is None:
                    continue
                extraer_de_sopa(soup_puerto)

                select_grupo = None
                for select in soup_puerto.find_all("select"):
                    if "64" in select.text and select.get("name") != nombre_puerto:
                        select_grupo = select
                        break
                if not select_grupo:
                    continue
                nombre_param = select_grupo.get("name")
                for opcion in select_grupo.find_all("option"):
                    params = {nombre_puerto: puerto, nombre_param: opcion.get("value")}
                    soup_pag = _get_pagina(sesion, url, params=params)
                    if soup_pag is not None:
                        extraer_de_sopa(soup_pag)
        except Exception as exc:
            logger.error("Error leyendo potencias ópticas en OLT (%s): %s", ip_olt, exc)
        finally:
            _cerrar_sesion(sesion, url_base)

    return potencias
