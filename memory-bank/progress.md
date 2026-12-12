# Progress

## Completado
- [x] Scraper OLT GPON (`olt_scraper.py`) y cliente MikroTik RouterOS v7 (`mikrotik_client.py`).
- [x] Monitoreo cada 5 minutos (`monitor.py`) y alertas por Telegram (`telegram_notifier.py`).
- [x] Limpieza de credenciales a `.env`, configuración de `AGENTS.md` y `memory-bank/`.
- [x] Diseño relacional completo y blindado en `supabase/schema.sql`.

## Pendiente por Fases
- [ ] **Fase 1:** Conexión Supabase, Login multi-sesión + Rate Limit, Healthcheck (Supabase / OLT / MikroTik) y respaldo diario.
- [ ] **Fase 2:** Dashboard Técnico OLT + MikroTik con filtro por etiquetas de zona y paginación multi-PON.
- [ ] **Fase 3:** Dashboard de Clientes y Cobranza (día de pago, Pagado/No pagado, conteo automático de adeudos y confirmación humana por Telegram con reversión).
- [ ] **Fase 4:** Dashboard Financiero (ingresos, costos de enlaces y material, cierre automático día 1 de cada mes).
- [ ] **Fase 5:** Empaquetado Docker `linux/arm64` para USB `ext4` en MikroTik RB5009 + Cloudflare Tunnel.
