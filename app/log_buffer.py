"""Buffer circular en memoria para diagnosticar logs desde /api/logs sin exponer secretos."""
from collections import deque
import logging
import os
import re
import threading

_MAX_LINES = 200
_SECRET_ENV_KEYS = (
    "OLT_PASSWORD",
    "MIKROTIK_PASSWORD",
    "SUPABASE_SERVICE_ROLE_KEY",
    "TELEGRAM_BOT_TOKEN",
    "SECRET_KEY",
    "ADMIN_PASSWORD",
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pass|secret|token|apikey|authorization)\s*([=:])\s*([^\s,;\"']+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_BOT_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


def redact_secrets(text: str) -> str:
    if not text:
        return text
    cleaned = text
    for key in _SECRET_ENV_KEYS:
        val = (os.getenv(key) or "").strip()
        if len(val) >= 3 and val in cleaned:
            cleaned = cleaned.replace(val, "***")
    cleaned = _BOT_URL_RE.sub("bot***", cleaned)
    cleaned = _BEARER_RE.sub("Bearer ***", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2***", cleaned)
    return cleaned


class MemoryLogHandler(logging.Handler):
    def __init__(self, maxlen: int = _MAX_LINES) -> None:
        super().__init__()
        self._lines: deque[str] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = redact_secrets(self.format(record))
            with self._lock:
                self._lines.append(msg)
        except Exception:
            self.handleError(record)

    def tail(self, n: int = 50) -> list[str]:
        with self._lock:
            if n <= 0:
                return []
            return list(self._lines)[-n:]


memory_log_handler = MemoryLogHandler()
memory_log_handler.setFormatter(
    logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
)


def install_memory_log_handler() -> None:
    root = logging.getLogger()
    if memory_log_handler not in root.handlers:
        root.addHandler(memory_log_handler)
