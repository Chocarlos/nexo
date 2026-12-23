# Releases Desktop y updater

🌐 **Español** · [English](releases.en.md)

El flujo de distribución usa GitHub Releases como fuente de artefactos. Cada build
native genera `artifact-manifest.json` dentro del directorio de release con versión,
plataforma, arquitectura y SHA-256 por archivo. El sidecar se construye en el runner
nativo de cada combinación de `desktop/target-matrix.json` y el smoke empaquetado exige
arranque offline, handshake IPC, composición de conversación y cierre limpio.

La matriz cubre Windows x64/ARM64, macOS x64/ARM64 y Linux x64/ARM64. Las etiquetas de
runner se mantienen explícitas para no confundir un build cruzado con una prueba nativa.

Cada target declara `ci` en `desktop/target-matrix.json`, y el workflow `desktop`
(`.github/workflows/desktop.yml`) toma su matriz de ahí (`scripts/check_desktop_matrix.py
--github-matrix`); el empaquetado y la preparación de releases viven en
`.github/workflows/release.yml` y `tests.yml` valida el runtime: los `"ci": "push"` se ejecutan en cada push/PR; macOS x64 es
`"ci": "manual"` y se ejecuta en el runner Intel estándar `macos-15-intel` con
`workflow_dispatch` y
`phase=desktop-macos-x64`. El target sigue siendo parte de la matriz de QA; el soporte de la 1.0 se limita a Windows x64 y Linux x64.

El updater local no descubre red por sí mismo: recibe un ZIP y un manifiesto externo,
valida versión, producto, canal, plataforma, arquitectura, SHA-256 y rutas seguras.

- `stable`: aplicación manual y manifiesto firmado requerido.
- `experimental`: puede ser unsigned únicamente con `--allow-unsigned` y
  `NEXO_EXPERIMENTAL_UNSIGNED_UPDATES=1` al mismo tiempo.
- `rollback`: restaura el backup transaccional disponible.

La firma del manifiesto está preparada con el verificador Ed25519 existente; mientras
no haya una clave pública de release configurada, un release stable se rechaza cerrado.

Los extras también son reversibles: `nexo extras rollback <id>` elimina de forma
transaccional el bundle verificado y su registro; restaurar una versión requiere una
nueva instalación explícita con su checksum.
