# Progress

## Completado
- [x] Scraper OLT GPON (`olt_scraper.py`) y cliente MikroTik RouterOS v7 (`mikrotik_client.py`).
- [x] Monitoreo cada 5 minutos (`monitor.py`) y alertas por Telegram (`telegram_notifier.py`).
- [x] Limpieza de credenciales a `.env`, configuración de `AGENTS.md` y `memory-bank/`.
- [x] Diseño relacional completo y blindado en `supabase/schema.sql`.
- [x] **Fase 1:** Cliente Supabase blindado (`soft_delete` exclusivo y soporte `sb_secret_`), Login multi-sesión simultánea con etiqueta de operador + Rate Limit, Healthcheck en vivo (`/api/health`: Supabase BD / OLT / MikroTik) con alerta `OK -> ERROR`, respaldo diario `.json.gz` por Telegram (03:00 AM) y migración a `lifespan`.
- [x] **Fase 2:** Sincronización segura OLT/MikroTik → Supabase (`app/sync_service.py`) sin sobrescritura de datos manuales, API protegida de zonas y asignación con auditoría (`app/zones_router.py`), navegación por vistas, contadores rápidos, filtros combinables en tiempo real, modal `+ Nueva Zona` y blindaje XSS en `templates/dashboard.html`.
- [x] **Fase 3:** Dashboard de Clientes y Cobranza (`/clients`), generación idempotente de pagos mensuales, API de clientes/pagos con candado anti-mass-edit y confirmación/reversión por Telegram (`telegram_worker.py`).
- [x] **Fase 4:** Dashboard de Métricas & Finanzas (`/finance`), gastos con soft delete y auditoría/Telegram, serie histórica y cierre mensual automático (día 1, 00:05).
- [x] **Fase 5:** Endurecimiento HTTPS/Cloudflare Tunnel (`Secure` cookies + headers HTTP de seguridad), `Dockerfile` (`python:3.11-slim`, `appuser`, `HEALTHCHECK`, `< 110 MB` RAM) y `.dockerignore` optimizados para `linux/arm64` sin `.env` en la imagen, guía completa en `README.md` (MikroTik RB5009 USB 16 GB `ext4` + `cloudflared` + Cloudflare Zero Trust Access OTP) y verificación en vivo de las 96 ONUs con `OLT_USER=interfaz`.

## Estado del Proyecto
- Todas las fases (1 a 5) completadas, verificadas en vivo y listas para exportar `monitor-redes.tar` a la USB de 16 GB del MikroTik RB5009.
