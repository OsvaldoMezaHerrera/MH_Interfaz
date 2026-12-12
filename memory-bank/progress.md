# Progress

## Completado
- [x] Scraper OLT GPON (`olt_scraper.py`) y cliente MikroTik RouterOS v7 (`mikrotik_client.py`).
- [x] Monitoreo cada 5 minutos (`monitor.py`) y alertas por Telegram (`telegram_notifier.py`).
- [x] Limpieza de credenciales a `.env`, configuración de `AGENTS.md` y `memory-bank/`.
- [x] Diseño relacional completo y blindado en `supabase/schema.sql`.
- [x] **Fase 1:** Cliente Supabase blindado (`soft_delete` exclusivo y soporte `sb_secret_`), Login multi-sesión simultánea con etiqueta de operador + Rate Limit, Healthcheck en vivo (`/api/health`: Supabase BD / OLT / MikroTik) con alerta `OK -> ERROR`, respaldo diario `.json.gz` por Telegram (03:00 AM) y migración a `lifespan`.
- [x] **Fase 2:** Sincronización segura OLT/MikroTik → Supabase (`app/sync_service.py`) sin sobrescritura de datos manuales, API protegida de zonas y asignación con auditoría (`app/zones_router.py`), navegación por vistas, contadores rápidos, filtros combinables en tiempo real, modal `+ Nueva Zona` y blindaje XSS en `templates/dashboard.html`.

## Pendiente por Fases
- [ ] **Fase 3:** Dashboard de Clientes y Cobranza (día de pago, Pagado/No pagado, conteo automático de adeudos y confirmación humana por Telegram con reversión).
- [ ] **Fase 4:** Dashboard Financiero (ingresos, costos de enlaces y material, cierre automático día 1 de cada mes).
- [ ] **Fase 5:** Empaquetado Docker `linux/arm64` para USB `ext4` en MikroTik RB5009 + Cloudflare Tunnel.
