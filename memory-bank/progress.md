# Progress

## Completado
- [x] Scraper OLT GPON (estado y potencia óptica RX con paginación).
- [x] Cliente MikroTik RouterOS v7 (`/rest/ppp/active`) y cruce por ID de suscriptor.
- [x] Alertas automáticas por Telegram en cambios Online/Offline.
- [x] Limpieza de credenciales del código fuente, `.gitignore` e inicialización de Git + `AGENTS.md` + `memory-bank/`.

## Pendiente por Fases
- [ ] **Fase 1:** Base de datos SQLite, Login con sesiones simultáneas, Healthcheck detallado (BD / OLT / MikroTik) y `docker-compose.yml` + guía Cloudflare Tunnel.
- [ ] **Fase 2:** Dashboard Técnico mejorado con etiquetas de zona filtrables, paginación multi-PON y escape seguro de HTML.
- [ ] **Fase 3:** Dashboard de Clientes y Cobranza Mensual (fecha de pago, ordenamiento por vencimiento, Pagado/No pagado, contador de meses de adeudo y confirmación humana por Telegram).
- [ ] **Fase 4:** Dashboard de Métricas Financieras (costos de enlaces, material, otros gastos, ganancias estimadas vs. reales y corte automático el día 1 de cada mes).
