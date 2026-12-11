# AGENTS.md — Proyecto MH (ISP Monitor & Gestión INTERNET MH)

## Propósito del Proyecto
Plataforma web operativa y financiera para **INTERNET MH** que unifica el monitoreo técnico GPON/PPPoE (OLT + MikroTik) con el control de suscriptores por zona, cobranza mensual, diagnóstico de fallos y métricas financieras.

## Stack Tecnológico
- **Backend:** Python 3.11 + FastAPI + Uvicorn + SQLite (`data/mh_isp.db`) + APScheduler.
- **Integraciones de Red:** Web scraping HTTPS a OLT GPON (`olt_scraper.py`), API REST RouterOS v7 (`mikrotik_client.py`) y Telegram Bot API (`telegram_notifier.py`).
- **Frontend:** HTML5 + Bootstrap 5 + JavaScript modular (diseño Mobile-First responsivo para celulares y escritorio).
- **Contenedores / Despliegue:** Docker (`docker-compose.yml` con volumen persistente `./data:/app/data`) + Cloudflare Tunnel (`cloudflared`) para acceso HTTPS 24/7 sin abrir puertos en el MikroTik.

## Reglas de Negocio y Seguridad (Obligatorias)
1. **Cero credenciales en código:** Toda clave o IP debe leerse de variables de entorno (`.env` mediante `python-dotenv`). Nunca escribir contraseñas ni tokens en `.py`, `.html` o `.md`.
2. **Login con sesiones simultáneas:** Usar cookies firmadas `HttpOnly` (`itsdangerous` / `SessionMiddleware`) sin límite de dispositivos concurrentes, permitiendo que múltiples operadores (padre, hijos/técnicos) ingresen simultáneamente con la misma credencial sin expulsarse entre sí.
3. **Confirmación humana por Telegram:** Todo cambio sensible (marcar pago/adeudo, editar fecha de pago, cambiar zona o registrar gastos) debe registrarse en bitácora y enviar notificación inmediata por Telegram (con opción de confirmar o revertir).
4. **Resiliencia y diagnóstico explícito:** Ningún fallo en OLT, MikroTik, BD o Telegram debe derribar FastAPI (`try/except` + `logging`). El dashboard debe mostrar el estado de salud individual de **Base de Datos**, **OLT** y **MikroTik** indicando exactamente cuál falla.
5. **Protección de estado:** Una lectura vacía o caída de red jamás debe sobrescribir ni borrar el historial de ONUs o pagos en `data/`.
6. **Cierre financiero mensual automático:** El día 1 de cada mes (`APScheduler`), consolidar el resumen financiero del mes cerrado (ingresos cobrados, pendientes, costos de enlaces troncales, material y utilidad/pérdida neta) y reiniciar el estado mensual de cobro arrastrando adeudos previos.

## Flujo de Trabajo para Agentes
- Antes de modificar código, lee `AGENTS.md`, `memory-bank/activeContext.md` y `memory-bank/progress.md`.
- Mantén el proyecto levantable con `docker compose up -d --build` y verifica que no queden secretos con `git status`.
- Actualiza `memory-bank/activeContext.md` y `memory-bank/progress.md` al cerrar cada fase.
