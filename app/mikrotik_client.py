import logging
import requests

logger = logging.getLogger("isp_monitor.mikrotik")


def obtener_clientes_pppoe(ip_mikrotik, usuario, password):
    url = f"http://{ip_mikrotik}/rest/ppp/active"

    try:
        respuesta = requests.get(url, auth=(usuario, password), timeout=10)
        if respuesta.status_code == 200:
            datos_json = respuesta.json()
            clientes_activos = []

            for conexion in datos_json:
                clientes_activos.append(
                    {
                        "nombre_usuario": conexion.get("name", "Desconocido"),
                        "servicio": conexion.get("service", ""),
                        "direccion_ip": conexion.get("address", ""),
                        "tiempo_activo": conexion.get("uptime", ""),
                    }
                )

            return clientes_activos

        logger.warning(
            "MikroTik REST API devolvió HTTP %s en %s",
            respuesta.status_code,
            ip_mikrotik,
        )
    except Exception as exc:
        logger.error("Error al consultar clientes PPPoE en MikroTik (%s): %s", ip_mikrotik, exc)

    return []
