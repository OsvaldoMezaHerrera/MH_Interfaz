# Active Context

## Estado Actual
- Repositorio `MH_Interfaz` sincronizado en GitHub (`main`) sin secretos en el código ni en logs.
- Arquitectura definitiva activa: **MikroTik RB5009 (USB 16 GB `ext4`, contenedor `linux/arm64`) + Supabase PostgreSQL (Free Tier con RLS) + Cloudflare Tunnel**.
- Esquema SQL relacional ejecutado y operativo en Supabase (`supabase/schema.sql`).
- **Fase 1 completada y verificada:**
  - Cliente Supabase blindado (`app/supabase_client.py`) compatible tanto con llaves `service_role` JWT clásicas como con llaves modernas `sb_secret_...`, con `try/except`, logging estructurado y únicamente `soft_delete` (`deleted_at` UTC ISO-8601; cero `.delete()` físicos).
  - Login multi-sesión simultánea (`app/auth.py` y `templates/login.html`) con selector obligatorio de operador (`Papá`, `Osvaldo`, `Hermano`), cookies firmadas `HttpOnly` de 14 días y Rate Limiting por IP (5 intentos / 15 min) con alerta a Telegram.
  - Diagnóstico de salud en tiempo real (`app/health.py` y `/api/health`) para **Supabase BD**, **OLT** y **MikroTik**, y respaldo diario automático `.json.gz` a las `03:00 AM` (`app/backup.py`).
- **Fase 2 completada y verificada:**
  - Sincronización segura OLT + MikroTik → Supabase (`app/sync_service.py`) usando `onu_code` con caché corto (10s/15s), candado contra colisiones de sesión en la OLT, protección ante respuestas vacías/errores de OLT (cero bajas o borrados) y regla estricta de no sobrescritura (para ONUs existentes solo actualiza `olt_description` y `pppoe_username` si coincidió; para ONUs nuevas asigna `"Sin Zona Asignada"` y extrae `full_name` limpio sin prefijo numérico `123-`).
  - Gestión protegida de etiquetas de zona (`app/zones_router.py`): `GET /api/zones`, `POST /api/zones` (validación anti-duplicados y formato hexadecimal) y `PATCH /api/subscribers/{subscriber_id}/zone` con límite de 5 ediciones/minuto por sesión, registro en `audit_logs` (`actor_label`, `old_value`, `new_value`) y notificación con botones inline `✅ Confirmar` / `↩️ Revertir cambio` por Telegram (`app/telegram_notifier.py`).
  - Dashboard Técnico renovado (`templates/dashboard.html` y `app/main.py`): navegación superior entre las 3 vistas (`1. Red & OLT`, `2. Clientes & Cobranza`, `3. Métricas & Finanzas`), contadores rápidos en vivo (`Total visibles`, `Online`, `Offline`, `Señal baja`), filtros combinables en tiempo real (zona, estado, potencia crítica `< -27 dBm` y buscador), columna `Zona` con badge de color + selector inline, modal `+ Nueva Zona` y blindaje estricto contra XSS (`textContent`, `escapeHtml`, `sanitizeHexColor`, cero `.innerHTML` dinámico).

## Siguiente Paso Inmediato
1. Verificar credenciales locales de OLT (`OLT_PASSWORD`) y MikroTik (`MIKROTIK_PASSWORD`) en `.env` cuando se opere en la LAN para lectura en vivo de ONUs y sesiones PPPoE.
2. Iniciar **Fase 3**: Dashboard de Clientes y Cobranza Mensual (`subscribers` + `monthly_payments`), ordenamiento por día de pago (`billing_day`), interruptor Pagado/No pagado, vista automática de adeudos (`v_subscriber_debt_summary`) y flujo completo de confirmación/reversión por Telegram.
