# Imagen base ligera multi-arquitectura (linux/arm64 para MikroTik RB5009 y linux/amd64 local)
FROM python:3.11-slim

# Evitar escritura de bytecode (.pyc) en la USB ext4 y forzar logs sin buffer
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Instalar certificados raíz actualizados y limpiar completamente cachés de apt
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# Crear usuario y grupo sin privilegios (no-root)
RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --create-home --shell /usr/sbin/nologin appuser

# Instalar dependencias Python usando ruedas precompiladas sin guardar caché
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && rm -rf /root/.cache /tmp/*

# Copiar código de la aplicación y preparar directorios de trabajo para appuser
COPY --chown=appuser:appuser . .
RUN mkdir -p /app/data /app/static \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

# Verificación periódica de salud sobre la ruta pública /login
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4).read()" || exit 1

# Un solo worker para mantener consumo de RAM <110 MB en RB5009 y evitar duplicar APScheduler
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
