# Active Context

## Estado Actual
- Repositorio `MH_Interfaz` sincronizado en GitHub (`main`) sin secretos en el código.
- Arquitectura definitiva aprobada: **MikroTik RB5009 (USB 16 GB `ext4`, contenedor `linux/arm64`) + Supabase PostgreSQL (Free Tier con RLS) + Cloudflare Tunnel**.
- Esquema SQL relacional creado en `supabase/schema.sql`.

## Siguiente Paso Inmediato
1. Ejecutar `supabase/schema.sql` en el SQL Editor de Supabase y agregar `SUPABASE_URL` y `SUPABASE_SERVICE_ROLE_KEY` al `.env` local.
2. Ejecutar **Fase 1** en Antigravity: conexión a Supabase, Login multi-sesión simultánea con selector de operador (`Papá`, `Osvaldo`, `Hermano`), diagnóstico `/api/health` (BD / OLT / MikroTik) y respaldo diario JSON a Telegram.
