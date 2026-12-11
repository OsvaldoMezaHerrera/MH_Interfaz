# Active Context

## Estado Actual
- Repositorio inicializado en `~/MH/isp-monitor` y sincronizado con `https://github.com/OsvaldoMezaHerrera/MH_Interfaz.git` (rama `main`).
- Credenciales extraídas de `app/main.py` hacia `.env` local (ignorado por `.gitignore`).
- Base operativa existente: lectura de OLT (`olt_scraper.py`), cruce con MikroTik (`mikrotik_client.py`), monitoreo cada 5 minutos (`monitor.py`), persistencia JSON (`state_store.py`) y notificaciones Telegram (`telegram_notifier.py`).

## Siguiente Paso Inmediato
Ejecutar **Fase 1**: Migrar persistencia a SQLite (`data/mh_isp.db`), implementar autenticación multi-sesión simultánea, diagnóstico de salud de servicios (`/api/health`) y blindar todas las llamadas externas con manejo de errores y `docker-compose.yml`.
