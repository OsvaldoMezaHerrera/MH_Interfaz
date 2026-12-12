# INTERNET MH — Plataforma Operativa, Técnica y Financiera 24/7

Sistema web autónomo para **INTERNET MH** diseñado para operar 24/7 directamente dentro del router **MikroTik RB5009UG+S+** (`linux/arm64`) sobre memoria USB de 16 GB (`ext4`), con base de datos PostgreSQL en **Supabase (Free Tier con RLS)** y acceso HTTPS global mediante **Cloudflare Tunnel + Cloudflare Zero Trust Access** a costo mensual **$0**.

---

## Arquitectura General

- **Backend & Monitoreo (`linux/arm64` / `linux/amd64`):** Python 3.11 (`python:3.11-slim`) + FastAPI + Uvicorn (1 worker, `< 110 MB` RAM, usuario sin privilegios `appuser`) + APScheduler.
- **Red Local de Baja Latencia (`< 1 ms`):** Conectado por interfaz virtual `veth1` (`192.168.8.250/24`) al bridge LAN del RB5009 para consultar directamente la **OLT GPON (`192.168.8.200`)** con usuario de lectura (`interfaz`) y el **MikroTik RB5009 (`192.168.8.254`)**.
- **Persistencia Segura en la Nube:** **Supabase PostgreSQL** con Row Level Security (RLS) activo en todas las tablas, políticas de borrado lógico (`deleted_at` / `ON DELETE RESTRICT`), cierre mensual automático el día 1 (`00:05`) y respaldo diario `.json.gz` enviado a Telegram (`03:00 AM`), evitando desgaste de escritura en la memoria USB.
- **Seguridad y Auditoría:**
  - Doble candado de acceso: **Cloudflare Zero Trust Access (OTP por correo)** en el borde + **Login interno multi-sesión** con selector de operador (`Papá`, `Osvaldo`, `Hermano`), cookies firmadas `HttpOnly` + `SameSite=Lax` + `Secure` (automático en HTTPS detrás de Cloudflare Tunnel y desactivado únicamente en `http://127.0.0.1` local) y bloqueo por IP (5 fallos / 15 min).
  - Cabeceras HTTP de endurecimiento en todas las respuestas: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` y `Referrer-Policy: strict-origin-when-cross-origin`.
  - Auditoría en `audit_logs` con confirmación humana en Telegram (`✅ Confirmar` / `↩️ Revertir cambio`) y límite anti-edición masiva (5 cambios/min por sesión).

---

## 1. Desarrollo y Prueba Local (Fedora / Linux `amd64`)

1. Crear `.env` en la raíz a partir de tus credenciales privadas (**nunca versionar `.env`**):

```dotenv
OLT_HOST=192.168.8.200
OLT_USER=interfaz
OLT_PASSWORD=<TU_OLT_PASSWORD>

MIKROTIK_HOST=192.168.8.254
MIKROTIK_USER=<TU_MIKROTIK_USER>
MIKROTIK_PASSWORD=<TU_MIKROTIK_PASSWORD>

TELEGRAM_BOT_TOKEN=<TU_TELEGRAM_BOT_TOKEN>
TELEGRAM_CHAT_ID=<TU_TELEGRAM_CHAT_ID>

SECRET_KEY=<TU_SECRET_KEY_ALEATORIA_64_HEX>
ADMIN_USER=<TU_ADMIN_USER>
ADMIN_PASSWORD=<TU_ADMIN_PASSWORD>

SUPABASE_URL=https://<TU_PROYECTO>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=<TU_SUPABASE_SERVICE_ROLE_KEY>
APP_TIMEZONE=America/Mexico_City
```

2. Iniciar Uvicorn localmente en `http://127.0.0.1:8000`:

```bash
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 2. Compilar y Exportar `monitor-redes.tar` (`linux/arm64`) desde Fedora

El MikroTik **RB5009UG+S+** utiliza arquitectura **ARM64 (`linux/arm64`)**. El archivo `.dockerignore` excluye automáticamente `.env`, `.git`, `memory-bank/`, `supabase/`, `.venv/`, `*.tar` y `__pycache__` para que ningún secreto ni archivo pesado entre en la imagen.

### 2.1 Habilitar emulación ARM64 en Buildx (solo la primera vez en Fedora)

```bash
docker run --privileged --rm tonistiigi/binfmt --install arm64
docker buildx create --name mh-builder --use 2>/dev/null || docker buildx use mh-builder
```

### 2.2 Construir la imagen `linux/arm64` y guardar `monitor-redes.tar`

```bash
docker buildx build --platform linux/arm64 -t monitor-redes:arm64 --load .
docker save monitor-redes:arm64 -o monitor-redes.tar
```

### 2.3 Verificación rápida del paquete antes de subirlo al router

```bash
ls -lh monitor-redes.tar
# Confirmar que NO exista ningún archivo .env dentro de /app en la imagen:
docker run --rm --platform linux/arm64 monitor-redes:arm64 ls -la /app
```

---

## 3. Preparar el MikroTik RB5009 (RouterOS v7 + USB 16 GB `ext4`)

### 3.1 Habilitar soporte de contenedores en RouterOS v7 (solo la primera vez)

1. Instala el paquete oficial `container-<version>-arm64.npk` (misma versión exacta de tu RouterOS v7 desde mikrotik.com/download) y reinicia el router.
2. Activa el permiso `container` en `device-mode`:

```routeros
/system/device-mode/update container=yes
```

> RouterOS solicitará presionar físicamente el botón **Mode/Reset** o desconectar la corriente del RB5009 durante la ventana de confirmación para validar el cambio.

### 3.2 Formatear la memoria USB de 16 GB en `ext4`

Conecta la memoria USB 3.0 de 16 GB al puerto USB del RB5009, identifica su nombre (habitualmente `usb1`) y formatéala en `ext4`:

```routeros
/disk print
/disk format-drive usb1 file-system=ext4 label=usb1
```

Configura el directorio temporal de extracción de imágenes en la propia USB para no ocupar el almacenamiento interno del RB5009:

```routeros
/container/config set registry-url=https://registry-1.docker.io tmpdir=usb1/pull
```

### 3.3 Crear interfaz `veth1` (`192.168.8.250/24`) en el Bridge LAN

Verifica el nombre de tu bridge LAN principal (`/interface/bridge print`, por defecto `bridge`) y conecta `veth1` para que el contenedor alcance directamente la OLT (`192.168.8.200`) y el MikroTik (`192.168.8.254`):

```routeros
/interface/veth add name=veth1 address=192.168.8.250/24 gateway=192.168.8.254
/interface/bridge/port add bridge=bridge interface=veth1
```

### 3.4 Cargar variables de entorno en `/container/envs` (sin `.env` en la imagen)

Ejecuta en la terminal de RouterOS (sustituyendo los marcadores `<...>` por tus valores reales):

```routeros
/container/envs
add list=mh-envs key=OLT_HOST value="192.168.8.200"
add list=mh-envs key=OLT_USER value="interfaz"
add list=mh-envs key=OLT_PASSWORD value="<TU_OLT_PASSWORD>"
add list=mh-envs key=MIKROTIK_HOST value="192.168.8.254"
add list=mh-envs key=MIKROTIK_USER value="<TU_MIKROTIK_USER>"
add list=mh-envs key=MIKROTIK_PASSWORD value="<TU_MIKROTIK_PASSWORD>"
add list=mh-envs key=TELEGRAM_BOT_TOKEN value="<TU_TELEGRAM_BOT_TOKEN>"
add list=mh-envs key=TELEGRAM_CHAT_ID value="<TU_TELEGRAM_CHAT_ID>"
add list=mh-envs key=SECRET_KEY value="<TU_SECRET_KEY_ALEATORIA_64_HEX>"
add list=mh-envs key=ADMIN_USER value="<TU_ADMIN_USER>"
add list=mh-envs key=ADMIN_PASSWORD value="<TU_ADMIN_PASSWORD>"
add list=mh-envs key=SUPABASE_URL value="https://<TU_PROYECTO>.supabase.co"
add list=mh-envs key=SUPABASE_SERVICE_ROLE_KEY value="<TU_SUPABASE_SERVICE_ROLE_KEY>"
add list=mh-envs key=APP_TIMEZONE value="America/Mexico_City"
```

### 3.5 Subir `monitor-redes.tar` a la USB e iniciar el contenedor

1. Desde Fedora, transfiere `monitor-redes.tar` directo a la memoria USB (`usb1`) del RB5009 por SCP (o súbelo desde WinBox → *Files* dentro de `usb1/`):

```bash
scp monitor-redes.tar <USUARIO_WINBOX>@192.168.8.254:/usb1/monitor-redes.tar
```

2. Crea e inicia el contenedor en RouterOS v7 con `start-on-boot=yes` y límite preventivo de RAM:

```routeros
/container/config set ram-high=256M

/container add \
    file=usb1/monitor-redes.tar \
    interface=veth1 \
    envlist=mh-envs \
    root-dir=usb1/containers/monitor-redes \
    hostname=internet-mh \
    dns=1.1.1.1 \
    logging=yes \
    start-on-boot=yes
```

3. Espera a que el estado cambie de `extracting` a `stopped` y arráncalo:

```routeros
/container print
/container start [find where hostname="internet-mh"]
```

4. Verifica en tu red LAN abriendo `http://192.168.8.250:8000/login` y elimina el archivo `.tar` temporal si deseas liberar espacio en la USB:

```routeros
/file remove usb1/monitor-redes.tar
```

---

## 4. Acceso HTTPS Global con Cloudflare Tunnel (`cloudflared`) y Zero Trust Access

Con `cloudflared` corriendo en la misma USB del RB5009 no necesitas IP pública fija ni abrir puertos de entrada en el firewall (`/ip/firewall/filter`) del MikroTik.

### 4.1 Crear el Túnel en Cloudflare Zero Trust

1. Ingresa a **Cloudflare Zero Trust** (`one.dash.cloudflare.com`) → **Networks** → **Tunnels** → **Create a tunnel**.
2. Selecciona **Cloudflared**, nómbralo `internet-mh-rb5009` y copia únicamente el **token** (`eyJhIjoi...`).
3. En la pestaña **Public Hostname**, agrega tu subdominio:
   - **Subdomain:** `mh` (ej. `mh.tudominio.com`)
   - **Service Type:** `HTTP`
   - **URL:** `192.168.8.250:8000` (apunta a `http://192.168.8.250:8000`)

> Al entrar tráfico por el túnel HTTPS, `cloudflared` inyecta `X-Forwarded-Proto: https` y `app/auth.py` activa automáticamente la bandera `Secure` (`HttpOnly; Secure; SameSite=Lax`) en las cookies de sesión.

### 4.2 Desplegar `cloudflare/cloudflared:latest` (`linux/arm64`) en el RB5009

RouterOS requiere una interfaz `veth` por contenedor. Crea `veth2` (`192.168.8.251/24`) en el mismo bridge LAN y levanta `cloudflared` en la USB:

```routeros
/interface/veth add name=veth2 address=192.168.8.251/24 gateway=192.168.8.254
/interface/bridge/port add bridge=bridge interface=veth2

/container/envs add list=cloudflared-envs key=TUNNEL_TOKEN value="<TU_CLOUDFLARE_TUNNEL_TOKEN>"

/container add \
    remote-image=cloudflare/cloudflared:latest \
    interface=veth2 \
    envlist=cloudflared-envs \
    cmd="tunnel --no-autoupdate run" \
    root-dir=usb1/containers/cloudflared \
    hostname=mh-cloudflared \
    dns=1.1.1.1 \
    logging=yes \
    start-on-boot=yes
```

*(Alternativa sin pull directo desde el router: en Fedora ejecuta `docker pull --platform linux/arm64 cloudflare/cloudflared:latest && docker save cloudflare/cloudflared:latest -o cloudflared.tar`, súbelo a `usb1/cloudflared.tar` y usa `file=usb1/cloudflared.tar` en lugar de `remote-image`).*

Una vez extraído, inicia el contenedor del túnel:

```routeros
/container print
/container start [find where hostname="mh-cloudflared"]
```

### 4.3 Activar Cloudflare Zero Trust Access (Doble Candado Gratuito con OTP por Correo)

Para impedir que terceros en Internet siquiera lleguen a la pantalla `/login` de FastAPI en el RB5009, habilita la capa gratuita de **Cloudflare Access** (gratuita hasta 50 usuarios):

1. En **Cloudflare Zero Trust** → **Access** → **Authentication** → **Login methods**, verifica que **One-time PIN** esté activo.
2. Ve a **Access** → **Applications** → **Add an application** → **Self-hosted**:
   - **Application name:** `INTERNET MH — Panel Operativo`
   - **Session Duration:** `1 month` (o `14 days` alineado con la sesión interna)
   - **Application domain:** `mh.tudominio.com`
3. Crea una política (**Policy**):
   - **Policy name:** `Operadores Familia MH`
   - **Action:** `Allow`
   - **Include rule → Selector:** `Emails` → ingresa únicamente los correos autorizados de **Papá**, **Osvaldo** y **Hermano**.
4. Guarda la aplicación.

Con esto el sistema opera con **doble candado**:
1. **Borde Cloudflare (Capa 1):** Requiere código OTP enviado al correo autorizado antes de enrutar cualquier paquete al túnel del RB5009.
2. **Aplicación FastAPI (Capa 2):** Login con `ADMIN_USER` / `ADMIN_PASSWORD`, selección de operador (`Papá`, `Osvaldo`, `Hermano`), cookies firmadas `HttpOnly` + `Secure` + `SameSite=Lax`, Rate Limit por IP y auditoría con botón `↩️ Revertir cambio` en Telegram.

---

## 5. Actualización del Contenedor en Producción

Cuando realices mejoras en el código desde Fedora:

1. Recompila y exporta `monitor-redes.tar` (`Sección 2.2`), y súbelo a `usb1/monitor-redes.tar`.
2. En RouterOS v7 detén y reemplaza únicamente el contenedor de la aplicación (tus variables en `mh-envs` y tus datos en Supabase permanecen intactos):

```routeros
/container stop [find where hostname="internet-mh"]
/container remove [find where hostname="internet-mh"]

/container add \
    file=usb1/monitor-redes.tar \
    interface=veth1 \
    envlist=mh-envs \
    root-dir=usb1/containers/monitor-redes \
    hostname=internet-mh \
    dns=1.1.1.1 \
    logging=yes \
    start-on-boot=yes

# Cuando termine de extraer (status=stopped):
/container start [find where hostname="internet-mh"]
```
