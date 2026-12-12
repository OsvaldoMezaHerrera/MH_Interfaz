import logging
import requests
from bs4 import BeautifulSoup
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger("isp_monitor.olt")


# --- FUNCIÓN DE LOGIN ---
def _login_olt(ip_olt, usuario, password):
    url_base = f"https://{ip_olt}"
    sesion = requests.Session()
    sesion.verify = False
    datos_login = {"username": usuario, "password": password}
    try:
        r = sesion.post(f"{url_base}/action/login.html", data=datos_login, timeout=10)
        if r.status_code == 200:
            return sesion, url_base
        logger.warning("Login OLT devolvió HTTP %s en %s", r.status_code, ip_olt)
    except Exception as exc:
        logger.error("Error de red al conectar con OLT (%s): %s", ip_olt, exc)
    sesion.close()
    return None, None


# --- FASE 1: LISTA BASE ---
def obtener_datos_olt(ip_olt, usuario, password):
    sesion, url_base = _login_olt(ip_olt, usuario, password)
    if not sesion:
        return {"error": "No se pudo conectar a la OLT"}

    try:
        resp_lista = sesion.get(f"{url_base}/action/onuauthinfo.html", timeout=10)
        if resp_lista.status_code != 200:
            return {"error": "No se pudo cargar la lista de ONUs"}

        soup_lista = BeautifulSoup(resp_lista.text, "lxml")
        redes_extraidas = []

        for fila in soup_lista.find_all("tr"):
            columnas = fila.find_all("td")
            if len(columnas) >= 3:
                onu_id = columnas[0].text.strip()
                if onu_id.startswith("GPON"):
                    redes_extraidas.append(
                        {
                            "id": onu_id,
                            "status": columnas[1].text.strip(),
                            "descripcion": columnas[2].text.strip(),
                            "rx_power_onu": "⏳ Cargando...",
                        }
                    )

        return redes_extraidas
    except Exception as exc:
        logger.error("Error leyendo lista de ONUs en OLT (%s): %s", ip_olt, exc)
        return {"error": f"Fallo al consultar ONUs en OLT: {exc.__class__.__name__}"}
    finally:
        sesion.close()


# --- FASE 2: POTENCIAS INTELIGENTES ---
def obtener_potencias_olt(ip_olt, usuario, password):
    sesion, url_base = _login_olt(ip_olt, usuario, password)
    potencias = {}

    if not sesion:
        return potencias

    try:
        resp_base = sesion.get(f"{url_base}/action/pononuopticalinfo.html", timeout=10)

        if resp_base.status_code == 200:
            soup_base = BeautifulSoup(resp_base.text, "lxml")

            def extraer_de_sopa(sopa):
                for fila in sopa.find_all("tr"):
                    cols = fila.find_all("td")
                    if len(cols) >= 3:
                        o_id = cols[0].text.strip()
                        if o_id.startswith("GPON"):
                            potencias[o_id] = cols[2].text.strip()

            extraer_de_sopa(soup_base)

            select_grupo = None
            for select in soup_base.find_all("select"):
                if "64" in select.text:
                    select_grupo = select
                    break

            if select_grupo:
                nombre_param = select_grupo.get("name")
                for opcion in select_grupo.find_all("option"):
                    valor_interno = opcion.get("value")
                    params = {"Port_ID": "PON1", nombre_param: valor_interno}

                    resp_pag = sesion.get(
                        f"{url_base}/action/pononuopticalinfo.html",
                        params=params,
                        timeout=10,
                    )
                    if resp_pag.status_code == 200:
                        extraer_de_sopa(BeautifulSoup(resp_pag.text, "lxml"))
    except Exception as exc:
        logger.error("Error leyendo potencias ópticas en OLT (%s): %s", ip_olt, exc)
    finally:
        sesion.close()

    return potencias
