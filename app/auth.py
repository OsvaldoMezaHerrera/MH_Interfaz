import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from typing import Any, Optional
from urllib.parse import parse_qs

from dotenv import load_dotenv
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from itsdangerous import BadData, BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.telegram_notifier import enviar_alerta_telegram

load_dotenv()

logger = logging.getLogger("isp_monitor.auth")

COOKIE_NAME = "mh_session"
COOKIE_SALT = "internet-mh-multi-session-v1"
SESSION_MAX_AGE_SECONDS = 14 * 24 * 60 * 60  # 14 días
VALID_OPERATORS = ("Papá", "Osvaldo", "Hermano")

MAX_FAILED_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 15 * 60  # 15 minutos

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def apply_security_headers(response: Response) -> Response:
    """Inyecta cabeceras HTTP de seguridad básicas en cualquier respuesta."""
    for header_name, header_value in SECURITY_HEADERS.items():
        response.headers.setdefault(header_name, header_value)
    return response

_FALLBACK_SECRET = secrets.token_urlsafe(48)
_rate_lock = threading.Lock()
_failed_attempts_by_ip: dict[str, list[float]] = {}
_locked_until_by_ip: dict[str, float] = {}

router = APIRouter()


def _get_serializer() -> URLSafeTimedSerializer:
    secret_key = (os.getenv("SECRET_KEY") or "").strip()
    if not secret_key or secret_key == "genera_una_clave_larga_aleatoria":
        logger.warning(
            "SECRET_KEY no definida o con valor de ejemplo en .env; "
            "usando clave efímera en memoria para esta ejecución."
        )
        secret_key = _FALLBACK_SECRET
    return URLSafeTimedSerializer(secret_key=secret_key, salt=COOKIE_SALT)


def create_session_token(username: str, operator: str) -> str:
    """
    Genera un token firmado sin estado en servidor.
    Cada dispositivo recibe su propia cookie firmada sin invalidar otras sesiones activas.
    """
    payload = {
        "user": username,
        "operator": operator,
        "sid": secrets.token_hex(8),
    }
    return _get_serializer().dumps(payload)


def verify_session_token(token: Optional[str]) -> Optional[dict[str, Any]]:
    """Valida firma criptográfica y vigencia de 14 días de la cookie de sesión."""
    if not token:
        return None
    try:
        data = _get_serializer().loads(token, max_age=SESSION_MAX_AGE_SECONDS)
        if not isinstance(data, dict):
            return None
        user = data.get("user")
        operator = data.get("operator")
        if not isinstance(user, str) or not user:
            return None
        if operator not in VALID_OPERATORS:
            return None
        return {"user": user, "operator": operator, "sid": data.get("sid", "")}
    except SignatureExpired:
        logger.info("Cookie de sesión expirada (>14 días).")
        return None
    except (BadSignature, BadData):
        logger.warning("Cookie de sesión con firma inválida rechazada.")
        return None
    except Exception as exc:
        logger.error("Error inesperado verificando sesión: %s", exc)
        return None


def get_session_from_request(request: Request) -> Optional[dict[str, Any]]:
    token = request.cookies.get(COOKIE_NAME)
    return verify_session_token(token)


def get_client_ip(request: Request) -> str:
    """Obtiene la IP real del cliente considerando Cloudflare Tunnel o conexión LAN directa."""
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "desconocida"


def _is_https_request(request: Request) -> bool:
    """
    Detecta si la petición llega por HTTPS directo o detrás de Cloudflare Tunnel
    revisando request.url.scheme y X-Forwarded-Proto (más respaldo CF-Visitor).
    """
    if request.url.scheme.lower() == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "").strip().lower()
    if forwarded_proto == "https" or any(
        part.strip() == "https" for part in forwarded_proto.split(",")
    ):
        return True
    cf_visitor = request.headers.get("cf-visitor", "").lower().replace(" ", "")
    if '"scheme":"https"' in cf_visitor:
        return True
    return False


def is_api_or_fetch_request(request: Request) -> bool:
    """Distingue peticiones API/fetch (401 JSON) de navegación HTML en navegador (redirect /login)."""
    path = request.url.path
    if path.startswith("/api/"):
        return True
    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        return True
    if (request.headers.get("x-requested-with") or "").lower() == "xmlhttprequest":
        return True
    return False


def _cleanup_expired_rate_limits_unlocked(now: float) -> None:
    expired_locks = [ip for ip, until in _locked_until_by_ip.items() if until <= now]
    for ip in expired_locks:
        _locked_until_by_ip.pop(ip, None)

    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
    empty_ips = []
    for ip, timestamps in _failed_attempts_by_ip.items():
        recent = [ts for ts in timestamps if ts > cutoff]
        if recent:
            _failed_attempts_by_ip[ip] = recent
        else:
            empty_ips.append(ip)
    for ip in empty_ips:
        _failed_attempts_by_ip.pop(ip, None)


def check_ip_lock(ip: str) -> int:
    """Devuelve segundos restantes de bloqueo para una IP, o 0 si no está bloqueada."""
    now = time.monotonic()
    with _rate_lock:
        _cleanup_expired_rate_limits_unlocked(now)
        until = _locked_until_by_ip.get(ip, 0.0)
        if until > now:
            return max(1, int(round(until - now)))
        return 0


def record_failed_login(ip: str, attempted_user: str, attempted_operator: str) -> tuple[bool, int, int]:
    """
    Registra un intento fallido de login.
    Retorna (triggered_lockout, lock_seconds, remaining_attempts).
    """
    now = time.monotonic()
    triggered_lockout = False
    lock_seconds = 0
    remaining_attempts = MAX_FAILED_ATTEMPTS

    with _rate_lock:
        _cleanup_expired_rate_limits_unlocked(now)
        until = _locked_until_by_ip.get(ip, 0.0)
        if until > now:
            return False, max(1, int(round(until - now))), 0

        attempts = _failed_attempts_by_ip.setdefault(ip, [])
        attempts.append(now)

        if len(attempts) >= MAX_FAILED_ATTEMPTS:
            _locked_until_by_ip[ip] = now + RATE_LIMIT_WINDOW_SECONDS
            _failed_attempts_by_ip.pop(ip, None)
            triggered_lockout = True
            lock_seconds = RATE_LIMIT_WINDOW_SECONDS
            remaining_attempts = 0
        else:
            remaining_attempts = MAX_FAILED_ATTEMPTS - len(attempts)

    logger.warning(
        "Intento de login fallido | ip=%s user=%s operator=%s locked=%s remaining=%d",
        ip,
        attempted_user,
        attempted_operator,
        triggered_lockout,
        remaining_attempts,
    )

    if triggered_lockout:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
        alerta = (
            "🚨 <b>ALERTA DE SEGURIDAD — LOGIN BLOQUEADO</b> 🚨\n"
            f"🌐 <b>IP:</b> <code>{html.escape(ip)}</code>\n"
            f"👤 <b>Usuario intentado:</b> <code>{html.escape(attempted_user or '(vacío)')}</code>\n"
            f"🏷️ <b>Operador seleccionado:</b> <code>{html.escape(attempted_operator or '(ninguno)')}</code>\n"
            "⛔ <b>Acción:</b> Bloqueo temporal de 15 minutos tras 5 intentos fallidos."
        )
        enviar_alerta_telegram(bot_token, chat_id, alerta)

    return triggered_lockout, lock_seconds, remaining_attempts


def clear_failed_logins(ip: str) -> None:
    with _rate_lock:
        _failed_attempts_by_ip.pop(ip, None)
        _locked_until_by_ip.pop(ip, None)


def _render_login_html(
    error_message: str = "",
    selected_operator: str = "",
    entered_username: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    template_path = "templates/login.html"
    if not os.path.exists(template_path):
        return HTMLResponse(
            content="<h1>Error: templates/login.html no encontrado</h1>",
            status_code=500,
        )

    with open(template_path, "r", encoding="utf-8") as f:
        content = f.read()

    if error_message:
        alert_html = (
            '<div class="alert alert-danger border-danger-subtle bg-danger bg-opacity-10 '
            'text-danger-emphasis py-2 px-3 mb-3 small" role="alert">'
            f"<strong>Atención:</strong> {html.escape(error_message)}"
            "</div>"
        )
    else:
        alert_html = ""

    content = content.replace("<!-- AUTH_ALERT -->", alert_html)
    content = content.replace("{{USERNAME_VALUE}}", html.escape(entered_username))
    for op in VALID_OPERATORS:
        placeholder = f"{{{{SELECTED_{op.upper()}}}}}"
        content = content.replace(placeholder, "selected" if selected_operator == op else "")

    return HTMLResponse(content=content, status_code=status_code, headers=SECURITY_HEADERS)


async def _parse_login_payload(request: Request) -> tuple[str, str, str]:
    content_type = (request.headers.get("content-type") or "").lower()
    raw_bytes = await request.body()
    raw_text = raw_bytes.decode("utf-8", errors="replace")

    if "application/json" in content_type:
        try:
            body = json.loads(raw_text) if raw_text else {}
        except json.JSONDecodeError:
            body = {}
        return (
            str(body.get("username") or "").strip(),
            str(body.get("password") or ""),
            str(body.get("operator") or "").strip(),
        )

    parsed = parse_qs(raw_text, keep_blank_values=True)
    return (
        (parsed.get("username", [""])[0] or "").strip(),
        parsed.get("password", [""])[0] or "",
        (parsed.get("operator", [""])[0] or "").strip(),
    )


@router.get("/login", response_class=HTMLResponse)
def mostrar_login(request: Request):
    ip = get_client_ip(request)
    lock_seconds = check_ip_lock(ip)
    if lock_seconds > 0:
        mins = max(1, (lock_seconds + 59) // 60)
        return _render_login_html(
            error_message=f"Demasiados intentos fallidos. IP bloqueada temporalmente ({mins} min restantes).",
            status_code=429,
        )
    return _render_login_html()


@router.post("/login")
async def procesar_login(request: Request):
    ip = get_client_ip(request)
    wants_json = is_api_or_fetch_request(request)

    lock_seconds = check_ip_lock(ip)
    if lock_seconds > 0:
        mins = max(1, (lock_seconds + 59) // 60)
        msg = f"IP bloqueada temporalmente por exceso de intentos. Intenta de nuevo en {mins} min."
        if wants_json:
            return JSONResponse(
                status_code=429,
                content={"ok": False, "detail": msg, "retry_after_seconds": lock_seconds},
            )
        return _render_login_html(error_message=msg, status_code=429)

    username, password, operator = await _parse_login_payload(request)

    if operator not in VALID_OPERATORS:
        msg = "Selecciona quién está operando el sistema (Papá, Osvaldo o Hermano)."
        if wants_json:
            return JSONResponse(status_code=400, content={"ok": False, "detail": msg})
        return _render_login_html(
            error_message=msg,
            entered_username=username,
            status_code=400,
        )

    expected_user = (os.getenv("ADMIN_USER") or "").strip()
    expected_pass = os.getenv("ADMIN_PASSWORD") or ""

    if not expected_user or not expected_pass:
        logger.error("ADMIN_USER o ADMIN_PASSWORD no están configurados en .env")
        msg = "Credenciales administrativas no configuradas en el servidor (.env)."
        if wants_json:
            return JSONResponse(status_code=503, content={"ok": False, "detail": msg})
        return _render_login_html(
            error_message=msg,
            selected_operator=operator,
            entered_username=username,
            status_code=503,
        )

    user_ok = hmac.compare_digest(username.encode("utf-8"), expected_user.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_pass.encode("utf-8"))

    if not (user_ok and pass_ok):
        locked, lock_secs, remaining = record_failed_login(ip, username, operator)
        if locked:
            mins = max(1, (lock_secs + 59) // 60)
            msg = (
                f"Se alcanzó el límite de {MAX_FAILED_ATTEMPTS} intentos fallidos. "
                f"Acceso bloqueado por {mins} minutos y notificado a administración."
            )
            code = 429
        else:
            msg = f"Usuario o contraseña incorrectos. Intentos restantes: {remaining}."
            code = 401

        if wants_json:
            return JSONResponse(status_code=code, content={"ok": False, "detail": msg})
        return _render_login_html(
            error_message=msg,
            selected_operator=operator,
            entered_username=username,
            status_code=code,
        )

    clear_failed_logins(ip)
    token = create_session_token(username=expected_user, operator=operator)
    logger.info("Inicio de sesión exitoso | operator=%s ip=%s", operator, ip)

    if wants_json:
        response: JSONResponse | RedirectResponse = JSONResponse(
            status_code=200,
            content={"ok": True, "operator": operator, "redirect": "/"},
        )
    else:
        response = RedirectResponse(url="/", status_code=303)

    is_secure = _is_https_request(request)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
    )
    return apply_security_headers(response)


@router.api_route("/logout", methods=["GET", "POST"])
def cerrar_sesion(request: Request):
    session = get_session_from_request(request)
    if session:
        logger.info(
            "Cierre de sesión | operator=%s ip=%s",
            session.get("operator"),
            get_client_ip(request),
        )
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(
        key=COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
    )
    return apply_security_headers(response)
