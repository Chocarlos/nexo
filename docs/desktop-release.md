# Distribucion de Nexo Desktop

🌐 **Español** · [English](desktop-release.en.md)

`npm run dist:unsigned` genera un instalador NSIS de Windows **sin firma** en
`desktop/release-unsigned/`. Es el canal de release sin firma aprobado para 1.0.
`dist` exige firma Authenticode; `dist:*:dev` genera QA local y no se distribuye.
Los modos son excluyentes y se identifican en `release-mode.json`.

El paquete contiene el sidecar y su manifiesto reproducible. La release incluye
`artifact-manifest.json` con SHA-256 por archivo y `SHA256SUMS.txt`; publique ambos
junto con el instalador. Este comando no publica nada por si mismo.

Antes de ejecutar el instalador, compare su SHA-256 con el publicado por el canal
de Nexo de confianza:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\Nexo Desktop-0.1.0-x64.exe'
```

Windows SmartScreen puede mostrar una advertencia de editor desconocido. Tras
verificar origen y hash, use **Mas informacion → Ejecutar de todas formas**.
Smart App Control puede bloquear completamente binarios sin firma; ese caso no
ofrece esta excepcion. No desactive una politica de seguridad para instalar.

Un checksum prueba coincidencia de bytes con la referencia, no la identidad del
editor. La distribucion firmada seguira siendo un canal separado. macOS/Linux
siguen siendo artefactos de portabilidad con validacion nativa pendiente.


## Repetir el build del sidecar

La reproducibilidad se compara dentro de la misma plataforma, arquitectura,
version de Python y entorno de dependencias. No se promete igualdad entre OS ni
entre versiones de Python/PyInstaller. Use Python 3.12 y un entorno de build
separado; conserve `pip freeze --all`, los commits y los manifiestos junto al
registro de QA. El pin de PyInstaller vive en `constraints-sidecar.txt`.

```powershell
python -m venv .venv-build
.venv-build/Scripts/python -m pip install -c constraints-ci.txt -c constraints-sidecar.txt -e ".[desktop,license]"
.venv-build/Scripts/python scripts/build_desktop_sidecar.py
Get-FileHash desktop/resources/bin/win/nexo-bridge.exe -Algorithm SHA256
```

En Linux/macOS use `.venv-build/bin/python` y `bin/linux/nexo-bridge` o
`bin/mac/nexo-bridge`. El script fuerza `SOURCE_DATE_EPOCH=1704067200`,
`PYTHONHASHSEED=0`, analisis limpio y comprueba el pin de PyInstaller. Comprueba
ademas que el binario y el grafo de imports saneado no expongan la ruta del usuario.

Guarde el binario y su `.manifest.json` fuera de la salida del build. Repita el
comando tras un commit que solo cambie documentacion: deben coincidir `sha256` y
`pyz_sha256`. Si cambia codigo o datos incluidos en el sidecar, compare dos builds
del nuevo commit; no espere el hash del commit anterior. Conserve ambas revisiones
y el diff: dos commits distintos con el mismo codigo congelado solo prueban
estabilidad frente a cambios ajenos al binario. No prueban equivalencia de codigo.

El wheel y el sdist **no estan acreditados como byte-reproducibles**: los ZIP y
metadatos conservan marcas de tiempo. El manifiesto describe bytes observados,
no convierte el wheel ni el instalador Electron en reproducibles.


## Canal de aviso y descarga

El canal es opt-in y nunca ejecuta el instalador. La publicación del release es
una acción humana separada. Elegir `owner/repo` implica confiar en ese repositorio;
no se descubre un canal automáticamente ni se envían credenciales al consultarlo.

```powershell
python -m nexo.updater check-release --repository OWNER/REPO --target windows-x64 --current-version 0.1.0
python -m nexo.updater download-release --repository OWNER/REPO --target windows-x64 --current-version 0.1.0 --output-dir DESCARGAS
```

La consulta solo obtiene metadatos del último release estable y `SHA256SUMS.txt`.
La descarga requiere otra acción explícita; valida SHA-256 y tamaño antes de
publicar el archivo local, y no sobrescribe archivos existentes. Los estados JSON
son `available`, `current`, `downloaded` o `failed`. Una falta de red es fallo
explícito, no prueba de que la instalación esté actualizada.

El release debe publicar instaladores `Nexo Desktop-VERSION-ARCH.exe`, `.dmg`,
`.AppImage` o `.deb`, según el target, y un `SHA256SUMS.txt` único con hashes GNU
SHA256SUMS. Targets: windows/macos/linux, x64/arm64. Linux usa AppImage por defecto;
`--format deb` elige deb. Solo HTTPS GitHub y sus hosts de assets permitidos;
metadatos hasta 1MiB, instalador hasta 1GiB y descarga con plazo acotado.
Checksums y metadatos del mismo canal no prueban identidad del editor ni sustituyen
firma. Desktop lo expone en Diagnóstico → «Canal de actualizaciones» (contrato
`release_channel: 1`): el usuario escribe `owner/repo` (no hay repositorio por
defecto), busca, ve versión, archivo, tamaño y SHA-256, elige la carpeta en un
diálogo nativo y aprueba por escrito la descarga; Desktop fija el destino y la
versión instalada y no ejecuta el instalador. El updater local `nexo update` y su
rollback siguen siendo un flujo separado.

En Linux x64, electron-builder expande ARCH a `x86_64` en AppImage y
`amd64` en deb; arm64 conserva `arm64`. El canal usa estos nombres nativos.
