# Nexo Desktop: desarrollo y empaquetado

🌐 **Español** · [English](README.en.md)

Aplicación Electron de Nexo. Esta página es la referencia técnica para
**desarrollar, probar y empaquetar** el Desktop. Si solo quieres usar la app,
lee la guía de usuario: [`docs/guide/desktop.md`](../docs/guide/desktop.md).

El runtime sigue siendo Python y local-first: Electron se comunica con un único
sidecar mediante NDJSON 0.7 por `stdio`, sin abrir un servidor ni dar al renderer
acceso general al sistema de archivos.

> **Estado.** La matriz de CI configura build, tests y empaquetado para Windows,
> macOS y Linux; su ejecución debe verificarse por target. Los paquetes `dist:*:dev` son artefactos sin firma para
> QA. El canal de release sin firma (`dist:unsigned`) y el firmado (`dist`) están
> descritos en [`docs/desktop-release.md`](../docs/desktop-release.md); todavía no
> hay un instalador publicado ni un updater de disponibilidad general.

## Capacidades

- Catálogo persistente de conversaciones: crear, activar, buscar, renombrar,
  archivar, restaurar y eliminar con confirmación y comprobación de propiedad.
- Estado aislado por `conversation_id`: una conversación en segundo plano no
  contamina el chat visible.
- Streaming de tokens, estado de cola y del runtime, cancelación y recuperación
  tras reconectar el sidecar.
- Selector de archivos, arrastrar y soltar y portapapeles para adjuntos; el
  renderer recibe IDs y metadatos, nunca rutas locales.
- Mensajes solo con adjuntos, historial con referencias y miniaturas acotadas.
- Selección de modelo, `reasoning_effort` y paralelismo de conversaciones.
- Aprobaciones locales y cloud con identidad decidida por el servidor, manifiesto
  visible y token estricto cuando corresponde; bandeja de aprobaciones.
- Interfaz en español e inglés (sigue el idioma del sistema o el elegido en
  Ajustes), tema claro/oscuro, paleta de comandos y navegación por teclado.

Abrir o revelar un adjunto con el sistema operativo sigue deshabilitado hasta
disponer de una primitiva segura ligada a la identidad en cada plataforma.
Staging, lectura, miniaturas y envío funcionan exclusivamente por ID.

## Requisitos

- Node.js 24 y npm, como en la CI. `--target=node20` es el destino de compilación
  del proceso main; no define la versión del toolchain de desarrollo.
- Python 3.10 o superior.
- Un checkout completo de Nexo: el Desktop necesita el paquete Python y
  `desktop/sidecar/nexo_bridge_entry.py`.
- Para chatear de verdad, al menos un backend de modelo configurado (Ollama es lo
  más simple). Ni el build ni los smokes activan cloud.
- Para empaquetar el sidecar: el extra Python `desktop` con las versiones fijadas
  en `constraints-sidecar.txt`.

## Desarrollo

Desde la raíz del repositorio:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[desktop]"
cd desktop
npm ci
npm run dev
```

En macOS/Linux activa el entorno con `source .venv/bin/activate`; los comandos npm
son los mismos.

`npm run dev` inicia Vite y Electron. Electron compila main/preload y lanza
`python -m nexo.cli bridge` como sidecar. El intérprete se elige así: la variable
`NEXO_PYTHON` si existe; si no, el Python del `.venv` del repositorio; si no, el
`python` del `PATH`. Para usar otra carpeta como proyecto, selecciónala desde la
app: el sidecar se reinicia con el scope nuevo.

`npm run dev:renderer` sirve solo el renderer en `http://localhost:5173/mock.html`
con datos de ejemplo y sin sidecar. `window.__demo` recorre estados
(`approval()`, `streaming()`, `error()`, `reconnecting()`, `down()`, `ready()`).

### Proveedores y credenciales

La sección **Ajustes → Modelos y proveedores** guarda el valor de un alias usado por
`api_key_env` en `models.yaml` (por ejemplo `OPENAI_API_KEY`) sin enviarlo al chat
ni volver a mostrarlo. El valor se delega al `CredentialStore` del backend: DPAPI
por usuario en Windows o el keyring del sistema cuando está disponible. Una
variable de entorno con el mismo nombre sigue teniendo prioridad. URLs, modelos y
perfiles siguen definidos en `models.yaml`.

## Verificación

Durante el desarrollo:

```powershell
cd desktop
npm run typecheck
npm test
npm run build
```

Pruebas end-to-end del renderer sobre el mock (Playwright + auditoría axe):

```powershell
npm run e2e
```

Presupuestos de rendimiento del bundle inicial (ver
[`src/renderer/perf/README.md`](src/renderer/perf/README.md)):

```powershell
npm run build:renderer
npm run perf
```

## Paquete sin firma para QA

```powershell
cd desktop
npm run dist:dev
npm run smoke:packaged
```

Por defecto los artefactos se escriben en `desktop/release-dev/`. En Windows:

- `release-dev/Nexo Desktop-<version>-x64.exe`: instalador NSIS sin firma.
- `release-dev/win-unpacked/Nexo Desktop.exe`: aplicación portable de QA.
- `release-dev/win-unpacked/resources/bin/nexo-bridge.exe`: sidecar congelado.

Para producir solo la carpeta desempaquetada o escribir fuera del checkout:

```powershell
npm run dist:dir:dev
npm run dist:dir:dev -- --output-dir C:\tmp\nexo-desktop-release-dev
```

También puedes definir `NEXO_DESKTOP_RELEASE_DEV_DIR`. Estos artefactos no están
firmados, pueden mostrar advertencias del sistema operativo y no se publican.

`smoke:packaged` usa un perfil aislado y una política local-only: inicia la app
empaquetada y exige handshake del sidecar, catálogo de conversaciones, comandos y
cierre limpio. Ese smoke no crea una ventana. El
[recorrido nativo del renderer](../docs/desktop-renderer-qa.md) comprueba también
el preload, la interfaz y una respuesta offline del sidecar empaquetado.

### Sidecar reproducible

Para construir el sidecar con el pin del empaquetador:

```powershell
python -m pip install -c constraints-sidecar.txt -e ".[desktop]"
npm run build:sidecar
```

El build fija `SOURCE_DATE_EPOCH` y `PYTHONHASHSEED=0` y deja
`nexo-bridge.exe.manifest.json` junto al binario con su SHA-256 y las versiones de
Python y PyInstaller. El xref de PyInstaller permite comprobar los imports: los
módulos `nexo` fuera del bundle no aparecen en el camino del bridge, así que no
se incluyen todos los submódulos dinámicamente. El build normaliza a `<user>` las
rutas del xref y verifica que no quede la ruta del perfil ni en el xref ni en el
ejecutable.

## Releases

| Canal | Comando | Salida | Uso |
|---|---|---|---|
| QA sin firma | `npm run dist:dev` | `desktop/release-dev/` | Pruebas internas; no se distribuye |
| Release sin firma | `npm run dist:unsigned` | `desktop/release-unsigned/` | Canal aprobado para 1.0, con SHA-256 publicados |
| Release firmado | `npm run dist` | `desktop/release/` | Exige Authenticode válido; falla cerrado |

El canal sin firma y cómo verificar el SHA-256 antes de instalar están en
[`docs/desktop-release.md`](../docs/desktop-release.md).

### Release firmado de Windows

```powershell
python -m pip install -e ".[desktop]"
cd desktop
npm ci
npm run signing:readiness
npm run dist
npm run verify:signatures
npm run smoke:installer:required
```

`npm run dist` congela y firma el sidecar, compila renderer/main, ejecuta
electron-builder 26 y copia el resultado a `desktop/release/`. Falla si la firma
Authenticode no es válida para el instalador, la app, el sidecar o los binarios
nativos incluidos. Para comprobar un release firmado ya generado:

```powershell
npm run smoke:packaged -- --release-dir release
npm run verify:signatures
```

Identidades soportadas:

```powershell
# Certificado OV/EV instalado en CurrentUser\My
$env:NEXO_WIN_CERT_SHA1 = "<thumbprint SHA1 sin espacios>"

# Alternativa CI: PFX local o base64
$env:WIN_CSC_LINK = "C:\secure\nexo-codesign.pfx"
$env:WIN_CSC_KEY_PASSWORD = "<password>"
```

Opcionalmente: `NEXO_WIN_CERT_SUBJECT_NAME`, `NEXO_WIN_CERT_AUTO_SELECT=1` y
`NEXO_SIGNTOOL_EXE` (también se aceptan `CSC_LINK` y `SIGNTOOL_EXE`). Configura
además `NEXO_WIN_EXPECTED_CERT_SHA1` o `NEXO_WIN_EXPECTED_PUBLISHER` para verificar
la identidad esperada. Nunca versiones el PFX ni imprimas contraseñas en logs.

La matriz configura artefactos QA para macOS y Linux; requieren sus propios
smokes nativos. Firma y notarización quedan para después de 1.0.

## Arquitectura

```text
Electron main  -- spawn -->  python -m nexo.cli bridge
      |                      sidecar Python local-first
      | NDJSON 0.7 por stdio
      v
preload (contextBridge: window.nexo)
      v
renderer React/TypeScript (estado por conversation_id, i18n es/en)
```

- **main** valida remitente, IDs y handshake; supervisa el sidecar, reconecta con
  backoff y mantiene las rutas fuera del renderer.
- **preload** opera con `contextIsolation: true`, `nodeIntegration: false` y
  `sandbox: true`; expone métodos concretos, nunca `ipcRenderer`.
- **renderer** consume DTO de una lista permitida y mantiene el estado separado
  por conversación.
- **sidecar** es la autoridad de propiedad, catálogo, adjuntos, modelos,
  aprobaciones, runtime y persistencia.

Contratos canónicos:

- [`docs/contracts/desktop-bridge.md`](../docs/contracts/desktop-bridge.md) y su
  export [`desktop-bridge.contract.json`](../docs/contracts/desktop-bridge.contract.json)
- [`docs/contracts/conversation-catalog.md`](../docs/contracts/conversation-catalog.md)
- [`docs/contracts/conversation-attachments.md`](../docs/contracts/conversation-attachments.md)
- [`docs/desktop-security.md`](docs/desktop-security.md): revisión contra la guía de
  seguridad de Electron, fuses y ASAR integrity.

El espejo TypeScript del protocolo está en `src/shared/protocol.ts`.

## Invariantes de seguridad

1. El renderer no recibe rutas, secretos, `ipcRenderer` ni acceso general a Node.
2. Toda mutación lleva identidad decidida por el servidor; main no infiere la
   conversación activa.
3. `confirm_strict` exige que la persona escriba el token exacto; nunca se
   autorrellena.
4. El stderr del sidecar va al log de la app, no al contenido del chat.
5. El Desktop no activa cloud ni HTTP por defecto. Todo envío a la nube requiere
   política, manifiesto y aprobación durable cuando corresponde.
6. La cancelación y el progreso de adjuntos se correlacionan con el ID de
   operación autoritativo, incluso antes o después del ACK.
7. Los eventos tardíos de una conversación eliminada no pueden recrearla.
8. Los estados `idle`, `queued`, `running`, `awaiting_approval`, `failed` e
   `interrupted` se proyectan sin mezclarlos con el estado del turno visible.

## Scripts

| Comando | Propósito |
|---|---|
| `npm run dev` | Vite + Electron con sidecar local |
| `npm run dev:renderer` | Solo el renderer (incluye `mock.html` con datos de ejemplo) |
| `npm run dev:electron` | Compila main/preload y abre Electron |
| `npm run typecheck` | Contratos TypeScript de renderer, main y E2E |
| `npm test` / `npm run test:watch` | Suite Vitest |
| `npm run e2e` | E2E del renderer con Playwright y axe |
| `npm run build` | Build de renderer, main y preload |
| `npm run build:renderer` / `npm run build:main` | Cada parte del build por separado |
| `npm run build:sidecar` | Congela el sidecar Python con PyInstaller |
| `npm run perf` | Presupuestos de rendimiento del bundle inicial |
| `npm run brand:generate` | Regenera PNG/ICO/ICNS desde `assets/brand/nexo-mark.svg` |
| `npm run dist:dev` / `npm run dist:dir:dev` | Instalador o carpeta sin firma para QA |
| `npm run dist:unsigned` | Release sin firma con manifiesto y SHA-256 |
| `npm run dist` / `npm run dist:dir` | Release firmado; falla sin identidad válida |
| `npm run signing:readiness` | Preflight de firma Windows |
| `npm run verify:signatures` / `npm run verify:signatures:dir` | Verifica Authenticode del release |
| `npm run smoke:packaged` | Smoke del ejecutable empaquetado |
| `npm run smoke:installer` / `npm run smoke:installer:required` | Instala, ejecuta y desinstala el release |

### Capturas de la documentación

Las capturas de `docs/assets/screenshots/` salen del mock con datos de ejemplo.
Para regenerarlas cuando cambie la interfaz:

```powershell
cd desktop
npm ci
node scripts/capture-doc-screenshots.mjs
```

Genera WebP por escena, idioma (es/en) y tema (claro/oscuro). Si el Chromium que
trae Playwright no está instalado, apunta `NEXO_CAPTURE_CHROMIUM` a uno existente.
