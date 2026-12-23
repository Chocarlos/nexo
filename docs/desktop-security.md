# Seguridad del Desktop Electron

🌐 **Español** · [English](desktop-security.en.md)

Nexo separa el renderer de Electron, el proceso main y el sidecar Python. Esta
lista documenta controles implementados y como comprobarlos. La confianza del
repositorio y la ejecucion de sus comandos se rigen por el
[modelo de seguridad del workspace](security-model.md); el sandbox de Chromium
no convierte los procesos Python del sidecar en un sandbox del sistema operativo.

## Controles y puntos de verificacion

| Frontera | Control vigente | Fuente y prueba |
|---|---|---|
| Renderer | `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`, `webSecurity: true`; no `allowRunningInsecureContent: true` | `desktop/src/main/main.ts`; `securityConfig.test.ts` |
| Preload | `contextBridge` publica la API tipada `window.nexo`; no publica `ipcRenderer` ni Electron. Las herramientas de ejecucion pasan por los permisos y aprobaciones del runtime | `desktop/src/preload/preload.ts`; `securityConfig.test.ts`, `preload.test.ts` |
| IPC | Solo el webContents esperado y su mainFrame pueden solicitar operaciones. Payloads tipados y validaciones del servidor; las aprobaciones pendientes y sus identificadores no se sustituyen por un booleano del cliente | `desktop/src/main/ipc.ts`; `ipc.test.ts` |
| Navegacion | Guardia global para cada webContents, navegacion y redirecciones limitadas al documento/origen permitido; ventanas nuevas denegadas, enlaces HTTP(S) permitidos abiertos en el navegador del sistema; webviews bloqueadas | `navigationPolicy.ts`, `securityGuards.ts` y sus pruebas |
| Permisos web | Denegados por defecto; solo escritura saneada de portapapeles desde el origen autorizado. No se concede lectura del portapapeles por esa excepcion | `navigationPolicy.ts`, `securityGuards.ts` y sus pruebas |
| CSP | Produccion conserva `default-src 'self'`, `script-src 'self'`, `connect-src 'self'`; no scripts remotos ni `unsafe-eval`. `style-src 'unsafe-inline'` permite los estilos de la UI; imagenes y fuentes admiten `data:` | `desktop/index.html`; `securityConfig.test.ts` |
| Origen de desarrollo | URL de desarrollo limitada a loopback; el paquete ignora `NEXO_RENDERER_URL` y carga su entrada local | `main.ts`, `devRendererUrl.ts` y sus pruebas |
| Credenciales | Main no fuerza el fallback de credenciales en archivo. El sidecar conserva su politica de almacenamiento seguro y fallo cerrado | `credentialPolicy.test.ts`; `docs/security-model.md` |
| Ejecutable | Fuses desactivan RunAsNode, NODE_OPTIONS e inspect; activan integridad de ASAR y OnlyLoadAppFromAsar | `desktop/electron-builder.yml`; comprobar tambien los flags del ejecutable real |
| Sidecar | Protocolo NDJSON validado, arranque supervisado, reinicios acotados y cierre limpio. El smoke empaquetado exige catalogos reales y shutdown reconocido | `sidecar.ts`, `sidecar.test.ts`; `scripts/smoke_desktop_packaged.py` |

Los fuses `EnableCookieEncryption` y `GrantFileProtocolExtraPrivileges` conservan
sus valores actuales (off y on). No se presentan como controles reforzados. La
aplicacion carga su renderer desde `file://`, con las guardias de navegacion
anteriores. Una herramienta de lectura puede mostrar fuses nuevos sin nombre:
no se deducen garantias adicionales de esos valores.

## Verificacion reproducible

Desde `desktop/`, con Node 24 y dependencias coherentes con `package-lock.json`:

```powershell
npm audit
npm audit --omit=dev
npm test -- --maxWorkers=2 src/main/securityConfig.test.ts src/main/securityGuards.test.ts src/main/navigationPolicy.test.ts src/main/credentialPolicy.test.ts src/main/sidecar.test.ts src/main/ipc.test.ts
```

El audit de produccion y el de todas las dependencias tienen alcances distintos.
Un resultado sin advisories es una observacion de ese lock y de la fecha de la
consulta; no prueba ausencia de vulnerabilidades desconocidas.

Para una prueba local sin firma, desde la raiz y con el Python del entorno de
build al principio de PATH:

```powershell
python scripts/build_desktop_dist.py --dir --unsigned-dev
python scripts/smoke_desktop_packaged.py --release-dir desktop/release-dev --timeout 120
```

Leer los fuses del ejecutable, desde `desktop/`:

```powershell
node node_modules/@electron/fuses/dist/bin.js read --app "release-dev/win-unpacked/Nexo Desktop.exe"
```

No reemplazar el wrapper de build por `electron-builder` directo para validar la
aplicacion completa: el wrapper genera primero el sidecar y sus metadatos. Un
paquete sin `resources/bin/nexo-bridge.exe` puede arrancar Electron y fallar antes
del handshake. El smoke usa un perfil temporal y no realiza llamadas a modelos.

Para comprobar tambien instalacion y desinstalacion NSIS de una entrega Windows
sin firmar, en un host de QA sin una instalacion previa de Nexo:

```powershell
python scripts/build_desktop_dist.py --unsigned-release
python scripts/smoke_desktop_installer.py --release-dir desktop/release-unsigned --unsigned-release --require-installer
```

El segundo comando exige metadatos `unsigned-release`, verifica el SHA-256 del
instalador antes de ejecutarlo y los archivos instalados contra su manifest antes
del arranque. Prueba composicion offline con APPDATA y datos Nexo temporales en
Windows, y exige la retirada del ejecutable al desinstalar. Sin
`--unsigned-release`, el verificador sigue exigiendo firmas. Los hashes locales
comprueban integridad; no autentican al publicador. Esta prueba no cubre una
actualizacion sobre una version anterior ni la aceptacion visual de la UI.

`--unsigned-dev` produce un artefacto de QA, marcado como no distribuible; no es
una release final. El instalador, update/rollback, la aceptacion en otras
arquitecturas y el gate `python scripts/test_phases.py full` se verifican por
separado. Firma/notarizacion y la seleccion del canal de publicacion son decisiones
explicitas de release y no se infieren del exito de este smoke.
