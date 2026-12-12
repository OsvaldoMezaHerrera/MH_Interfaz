# Project Brief — Proyecto MH (INTERNET MH)

## Objetivo
Construir el sistema operativo web 24/7 de **INTERNET MH**, ejecutándose de forma autónoma en el MikroTik RB5009 (USB 16 GB `ext4`, contenedor ARM64) con base de datos PostgreSQL en Supabase y salida HTTPS por Cloudflare Tunnel a costo operativo $0.

## Alcance por Fases
- **Fase 1:** Esquema SQL en Supabase (`supabase/schema.sql`), cliente PostgreSQL/Supabase seguro, Login multi-sesión simultánea con etiqueta de operador y Rate Limit, `/api/health` (Supabase BD / OLT / MikroTik) y respaldo diario por Telegram.
- **Fase 2:** Dashboard Técnico OLT + MikroTik responsivo con CRUD de etiquetas de zona (`zones`), filtro por zona/estado, soporte multi-PON y escape estricto contra XSS.
- **Fase 3:** Dashboard de Clientes y Cobranza Mensual (`subscribers` + `monthly_payments`), ordenamiento por día de pago (`billing_day`), interruptor Pagado/No pagado, vista automática de meses de adeudo (`v_subscriber_debt_summary`) y confirmación humana por Telegram con botón Revertir.
- **Fase 4:** Dashboard de Métricas Financieras (`expenses` + `monthly_closures`), KPIs en vivo (pagados, pendientes, morosos, ingreso estimado vs. cobrado, gastos de enlaces/material) y cierre automático el día 1 de cada mes.
- **Fase 5:** Build multi-arquitectura `linux/arm64` (`monitor-redes.tar`) y despliegue en producción en MikroTik RB5009 + Cloudflare Tunnel (`cloudflared`).
