# Seguridad de Nexo Desktop

🌐 **Español** · [English](desktop-security.en.md)

Revision del codigo en este checkout contra la [guia oficial de seguridad de Electron](https://www.electronjs.org/docs/latest/tutorial/security/), junto con [ASAR Integrity](https://www.electronjs.org/docs/latest/tutorial/asar-integrity) y [Electron Fuses](https://www.electronjs.org/docs/latest/tutorial/fuses). Referencias `archivo:linea` son relativas a `desktop/`.

## Checklist verificado

| Recomendacion | Estado y evidencia | Prueba que lo fija |
|---|---|---|
| Cargar contenido confiable; sin contenido remoto en la ventana privilegiada | **Cumple.** La app carga el renderer local empaquetado o un dev server de loopback solamente: `src/main/main.ts:20-30,156-160`; `src/main/devRendererUrl.ts:11-39`. La guardia bloquea otros documentos: `src/main/navigationPolicy.ts:122-128`. | `src/main/devRendererUrl.test.ts`; `src/main/navigationPolicy.test.ts`; `src/main/securityGuards.test.ts` |
| `nodeIntegration` desactivado | **Cumple:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| `contextIsolation` activado | **Cumple:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| Sandbox del renderer activado | **Cumple:** `src/main/main.ts:151-154`. | `src/main/securityConfig.test.ts` |
| `webSecurity` no se desactiva | **Cumple**, se establece en `true`: `src/main/main.ts:151-154`. No se configura `allowRunningInsecureContent` ni funciones Blink experimentales. | `src/main/securityConfig.test.ts` |
| CSP restrictiva | **Cumple en produccion:** `index.html:5-16` limita scripts y conexiones a self; permite estilos inline y datos para imagenes/fuentes. Vite relaja CSP solo en desarrollo: `vite.config.ts` (transformIndexHtml). | `src/main/securityConfig.test.ts` |
| Navegacion y ventanas nuevas limitadas | **Cumple:** `src/main/securityGuards.ts:26-42` protege cada `webContents`; `src/main/navigationPolicy.ts:122-133` solo deja el documento de la app y bloquea ventanas. Solo URLs HTTP(S) se abren externamente: `src/main/navigationPolicy.ts:114-119`. | `src/main/securityGuards.test.ts`; `src/main/navigationPolicy.test.ts` |
| `shell.openExternal` solo con URL saneada | **Cumple:** recibe exclusivamente el resultado HTTP(S) de `externalBrowserUrl`: `src/main/securityGuards.ts:16-22,27-29,31-37`; politica en `src/main/navigationPolicy.ts:114-119`. | `src/main/securityGuards.test.ts`; `src/main/navigationPolicy.test.ts` |
| Solicitudes y comprobaciones de permisos | **Cumple:** ambos handlers instalados en la sesion por defecto tras `whenReady`: `src/main/main.ts:349-352`; politica restrictiva en `src/main/securityGuards.ts:48-55` y `src/main/navigationPolicy.ts:138-156`. Solo clipboard sanitizado del documento propio se concede. | `src/main/securityGuards.test.ts` |
| `<webview>` deshabilitado | **Cumple:** `will-attach-webview` siempre cancela: `src/main/securityGuards.ts:39-42`. No se usa `allowpopups` ni se procesan opciones de webview. | `src/main/securityGuards.test.ts` |
| Protocolo y `file://` | **Excepcion controlada:** renderer empaquetado usa `file://` local, no contenido remoto; valida ruta exacta: `src/main/navigationPolicy.ts:77-111`. electron-builder conserva `grantFileProtocolExtraPrivileges` por este uso: `electron-builder.yml:34-39`. Migrar a protocolo propio queda pendiente. | `src/main/navigationPolicy.test.ts` |
| IPC valida origen, frame y payload | **Cumple:** los listeners y handlers pasan por `trusted`, exigiendo el `webContents` esperado y su frame principal: `src/main/ipc.ts:145-169`; handlers validan payload con helpers tipados/limites (p.ej. `src/main/ipc.ts:172-180,445-480`). Preload expone metodos concretos, nunca `ipcRenderer`: `src/preload/preload.ts:13-119`. | `src/main/ipc.test.ts`; `src/preload/preload.test.ts` |
| Fuses de Electron | **Cumple en paquetes electron-builder:** desactiva Node CLI/environment/inspect, exige ASAR y su integridad: `electron-builder.yml:41-47`. | `src/main/securityConfig.test.ts` fija la configuracion; inspeccion real de release-dev del 10-10-2026: ver apartado inferior. |
| ASAR integrity | **Configurado:** `asar: true` y `enableEmbeddedAsarIntegrityValidation: true`: `electron-builder.yml:31,41-47`. | `src/main/securityConfig.test.ts` fija la configuracion; hash embebido y archivos ASAR verificados: ver apartado inferior. |
| Actualizaciones | **No implementado.** No se encontro updater, dependencia `electron-updater`, `autoUpdater` ni `checkForUpdates` en el codigo o manifiesto. Los paquetes deben actualizarse por un proceso de release confiable. | Ausencia verificada con busqueda en `desktop/`; no hay flujo de actualizacion que probar. |
| Version actual de Electron y dependencias | El manifiesto declara Electron `^44.5.1`; el lock fija la version instalada. Dependencias empaquetadas: `npm audit --omit=dev` debe permanecer sin high/critical. La auditoria completa incluye herramientas de desarrollo y se informa abajo. | `npm audit --omit=dev`; `npm audit` |

## Artefacto realmente inspeccionado (10-10-2026)

npm.cmd --prefix desktop run dist:dir:dev: exit 0, 273.45 s. Electron 44.5.1,
electron-builder 26.17.0, Node 24.19.0; paquete release-dev/win-unpacked.
Se inspecciono el archivo del ejecutable sin ejecutarlo (Smart App Control).

@electron/fuses 1.8.0 read --app confirma RunAsNode, NodeOptions y NodeCliInspect
desactivados; EmbeddedAsarIntegrityValidation y OnlyLoadAppFromAsar activados.
CookieEncryption permanece desactivado y GrantFileProtocolExtraPrivileges
activado por el renderer local file://. El lector antiguo etiqueta un fuse
adicional como undefined; no se infiere su nombre ni se cambia por esa salida.

El recurso PE INTEGRITY/ELECTRONASAR contiene SHA256 para resources\app.asar.
Coincide con el hash de su cabecera:
c1e2640b923b0601b79fd37de58203d33107561825ac5c8385b0031a2c5ef356.
Los hashes SHA256 de sus **6652 archivos** coinciden; **0 sourcemaps** en ASAR.
Esta inspeccion acredita integridad/configuracion, no firma del editor ni
arranque funcional de un ejecutable bloqueado por la politica de Windows.

## Resultado de auditoria de dependencias

npm audit --omit=dev: exit 0, **0 vulnerabilidades**.
npm audit completo: exit 1, **8 moderate / 0 high / 0 critical**.

El estado anterior de 13 avisos se corrigio con audit fix sin --force y
actualizacion justificada de Vitest a 4.1.11 (Vite 6 se conserva). Desaparecen
shell-quote/source-map-js/tinypool y @vitest/mocker vulnerables. Vitest 4 exige
Node >=20, y CI/local usan Node 24; se declaran los tipos Node explicitamente.
Typecheck: exit 0; Vitest completo: 91 archivos/1191 tests; build: exit 0.

Los ocho avisos moderados actuales son una cadena de desarrollo:
sprintf-js → roarr → global-agent → @electron/get → app-builder-lib,
con electron-builder/dmg-builder/electron-builder-squirrel-windows afectados.
El advisory GHSA-hp3w-g68c-fv3c es DoS por precision de formato no acotada.
El audit propone electron-builder 26.5.0 como cambio fuera del rango actual;
no se aplica --force ni se degrada el builder ya validado. La cadena se usa
para descargar/empaquetar en desarrollo, no como dependencia de produccion de
la app (audit omit=dev limpio). Los avisos se conservan visibles para revisar
cuando exista una actualizacion compatible, sin afirmar audit completo limpio.

Los manifests modificados son necesarios para el arreglo de seguridad y
dist:unsigned. El canal sin firma, hashes y advertencias estan en
docs/desktop-release.md.
