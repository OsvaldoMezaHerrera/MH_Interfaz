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

- **Fase 3 completada y verificada:**
  - `app/billing_service.py`: `ensure_current_month_payments(billing_month)` idempotente (`ON CONFLICT (subscriber_id, billing_month) DO NOTHING`); se ejecuta al arrancar, al listar el mes corriente y el día 1 a las 00:01.
  - `app/clients_router.py`: `GET /api/clients` (vista `v_subscriber_debt_summary` + pago del mes, orden `billing_day` → nombre), `PATCH /api/clients/{id}` y `POST /api/clients/{id}/toggle-payment`, con candado de 5 modificaciones/min por sesión (HTTP 429 + alerta 🚨 Telegram) y registro en `audit_logs` (`old_value`/`new_value`).
  - `app/telegram_worker.py` (APScheduler, 10 s, `getUpdates` con offset en memoria, solo chat autorizado): `confirm:<token>` → `CONFIRMADO`; `revert:<token>` → restaura `old_value` en `subscribers`/`monthly_payments`, `REVERTIDO` + `reverted_at`. También revierte cambios de zona.
  - `templates/clients.html` (`/clients`): tarjetas resumen, filtros (mes, zona, estado de pago, día de corte, búsqueda), agrupado por día de pago, badges de adeudo, botón Pagado/No pagado y modal de edición; sin `innerHTML` dinámico (XSS).
  - Verificado con un suscriptor de prueba (soft-deleted después): pago, edición, reversión y 429.

- **Fase 4 completada y verificada:**
  - `app/finance_service.py`: `get_monthly_metrics` (en vivo o desde `monthly_closures`), serie de 12 meses y `close_month_and_rollover` (idempotente con `ON CONFLICT (billing_month) DO NOTHING`, soporta simulación, genera pagos del mes corriente sin borrar adeudos y envía resumen a Telegram). Programado en APScheduler el día 1 a las 00:05.
  - `app/finance_router.py`: `GET /api/finance/summary`, `POST /api/finance/expenses`, `POST /api/finance/expenses/{id}/delete` (soft delete), `POST /api/finance/close-month` (`dry_run` por defecto). Gastos con auditoría, Telegram con ✅/↩️ y candado de 5 cambios/min; meses cerrados no admiten gastos nuevos ni anulaciones.
  - `app/telegram_worker.py`: Revertir un gasto nuevo hace soft delete; revertir una anulación lo restaura.
  - `templates/finance.html` (`/finance`, tema oscuro, Chart.js) y pestaña 3 habilitada en las tres vistas.
  - Cierre real: solo meses terminados; el cierre agrupa MANTENIMIENTO + OTROS en `other_expenses_cost`.

- **Ajuste previo a Fase 5:**
  - `+ Registrar Cliente` (`/clients`): `POST /api/clients` (alta + pago del mes + auditoría + Telegram con Revertir = soft delete) y `GET /api/clients/available-networks` (ONUs de la OLT y PPPoE de MikroTik, marcando asignadas). ONU manual permitida; ONU/PPPoE duplicados devuelven 409.
  - `app/olt_scraper.py`: corregido el envío del formulario de login de la OLT (`POST /action/main.html` con `user`, `pass`, `who=100`, `Referer` y `User-Agent`), cierre de sesión limpio y soporte multi-PON; lectura verificada en vivo de 96 ONUs y 96 potencias ópticas en `192.168.8.200`.
  - `app/log_buffer.py`, `GET /api/logs` y botón `Ver Logs` en `templates/dashboard.html`: últimas 50 líneas de log en memoria con secretos redactados.

- **Fase 5 completada y verificada (Lista para producción en RB5009):**
  - Endurecimiento de cookies y cabeceras HTTP (`app/auth.py` y `app/main.py`): activación automática de `secure=True` (`httponly=True`, `samesite="lax"`) cuando la petición llega por `https` o detrás de Cloudflare Tunnel (`X-Forwarded-Proto: https` / `CF-Visitor`), dejándolo en `False` únicamente en `http://127.0.0.1` local, más cabeceras globales `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` y `Referrer-Policy: strict-origin-when-cross-origin`.
  - Empaquetado multi-arquitectura optimizado para `linux/arm64` y `linux/amd64` (`Dockerfile` y `.dockerignore`): base `python:3.11-slim` sin compiladores pesados, limpieza completa de cachés de `apt` y `pip --no-cache-dir`, ejecución como usuario no-root (`appuser`), `EXPOSE 8000`, `HEALTHCHECK` hacia `http://127.0.0.1:8000/login`, un solo worker (`< 110 MB` RAM en el RB5009) y exclusión estricta de `.env`, `.env.*`, `.git`, `memory-bank/`, `supabase/`, `.venv/`, `*.tar`, `*.zip` y `__pycache__/`.
  - Guía completa de despliegue en `README.md`: compilación y exportación de `monitor-redes.tar` (`linux/arm64`) desde Fedora con `docker buildx`, preparación de USB 16 GB `ext4` en RouterOS v7, red virtual `veth1` (`192.168.8.250/24`, gateway `192.168.8.254`) en el bridge LAN, carga de secretos en `/container/envs` (`start-on-boot=yes`) y despliegue de `cloudflare/cloudflared:latest` apuntando a `http://192.168.8.250:8000` con doble candado gratuito en Cloudflare Zero Trust Access (OTP por correo).
  - Verificación en vivo con nuevas credenciales (`.env` con usuario Normal de lectura `OLT_USER=interfaz` y nuevo `ADMIN_PASSWORD`): Uvicorn reiniciado en puerto `8000`, `/api/health` en `OK` (Supabase BD, OLT `192.168.8.200` y MikroTik `192.168.8.254`) y `/api/redes?force=true` leyendo las **96 ONUs** (93 Online, 3 Offline) sin rechazos.

## Siguiente Paso Inmediato
1. **Todas las fases (1 a 5) completadas.** Sistema listo para compilar `monitor-redes.tar` (`linux/arm64`) y desplegarlo en la USB de 16 GB (`ext4`) del MikroTik RB5009 siguiendo `README.md`.
