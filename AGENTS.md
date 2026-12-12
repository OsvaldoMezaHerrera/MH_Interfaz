# AGENTS.md — Proyecto MH (ISP Monitor & Gestión INTERNET MH)

## Propósito del Proyecto
Plataforma web operativa, técnica y financiera 24/7 para **INTERNET MH** que unifica el monitoreo GPON/PPPoE (OLT + MikroTik RB5009) con la gestión de suscriptores por zona, cobranza mensual, diagnóstico explícito de fallos y métricas financieras.

## Arquitectura y Despliegue ($0/mes)
- **Contenedor Local en Router (`linux/arm64`):** Python 3.11 + FastAPI + Uvicorn + APScheduler corriendo dentro del **MikroTik RB5009UG+S+** sobre memoria USB de 16 GB formateada en `ext4` (conectado por `veth1` al bridge LAN para leer la OLT `192.168.8.200` y MikroTik `192.168.8.254` con latencia <1 ms, sin depender de PC encendida).
- **Base de Datos en la Nube:** **Supabase (PostgreSQL Free Tier)** con Row Level Security (RLS) activado en todas las tablas y acceso exclusivo mediante `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY` desde el contenedor (evita desgaste de escritura en la USB y garantiza respaldos automáticos).
- **Acceso Web Global HTTPS:** **Cloudflare Tunnel (`cloudflared` ARM64)** apuntando al puerto `8000` sin abrir puertos públicos en el firewall del RB5009.
- **Frontend:** HTML5 + Bootstrap 5 + JavaScript modular (Mobile-First responsivo para celulares y escritorio).

## Reglas de Negocio y Seguridad (Obligatorias)
1. **Cero credenciales en código:** Toda clave, URL de Supabase o IP debe leerse de variables de entorno (`.env` mediante `python-dotenv`). Nunca escribir secretos en `.py`, `.html`, `.sql` o `.md`.
2. **Login con sesiones simultáneas + Identidad de operador:** Usar cookies firmadas `HttpOnly` (`itsdangerous` / `SECRET_KEY`, duración 14 días) sin invalidar sesiones previas, permitiendo que padre, hermanos y técnicos entren simultáneamente con `ADMIN_USER` eligiendo su etiqueta de operador (`Papá`, `Osvaldo`, `Hermano`) para la bitácora. Incluir Rate Limiting en `/login` (máx. 5 fallos por IP cada 15 min) con alerta a Telegram.
3. **Cero borrados destructivos (Soft Delete + Restrict):** Ningún endpoint puede ejecutar `DELETE` físico sobre `subscribers`, `monthly_payments`, `zones` o `expenses`. Usar `deleted_at` (Soft Delete) y restricciones `ON DELETE RESTRICT` en SQL.
4. **Confirmación humana por Telegram con reversión:** Todo cambio en pagos, fechas de corte, tarifas, zonas o gastos debe guardarse en `audit_logs` (`old_value` / `new_value`) y enviarse al Telegram de administración con botón inline `✅ Confirmar` / `↩️ Revertir cambio`. Limitar ediciones masivas a máx. 5 cambios por minuto por sesión.
5. **Diagnóstico explícito de salud (`/api/health`):** Ningún fallo en Supabase, OLT, MikroTik o Telegram debe derribar FastAPI (`try/except` + `logging`). Mostrar estado y latencia individual de **Supabase BD**, **OLT (`192.168.8.200`)** y **MikroTik (`192.168.8.254`)**, alertando por Telegram ante cualquier caída.
6. **Cierre financiero mensual automático:** El día 1 de cada mes (`00:05`), consolidar el resumen financiero del mes cerrado en `monthly_closures` y generar los registros pendientes (`is_paid = FALSE`) del nuevo mes para todos los suscriptores `ACTIVO`.

## Flujo de Trabajo para Agentes
- Antes de modificar código, lee `AGENTS.md`, `memory-bank/projectbrief.md`, `memory-bank/activeContext.md` y `supabase/schema.sql`.
- Mantén el Dockerfile compatible con multi-arquitectura (`linux/amd64` para pruebas locales y `linux/arm64` para MikroTik RB5009).
- Actualiza `memory-bank/activeContext.md` y `memory-bank/progress.md` al concluir cada fase.
