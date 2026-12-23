# Permisos y seguridad

🌐 **Español** · [English](permissions-and-safety.en.md)

Nexo trabaja sobre tus archivos y puede ejecutar comandos, así que todo lo que hace
pasa por la misma política, uses la terminal, el Desktop, la Console, la API o un
editor. Esta guía explica qué hace solo, qué te pregunta y cómo deshacer cambios.

## Los tres modos de permiso

Cada conversación tiene su propio modo. Empieza siempre en **Preguntar antes**.

| Operación | Preguntar antes (`ask`) | Aceptar ediciones (`accept_edits`) | Automático (`automatic`) |
|---|---|---|---|
| Buscar, listar y leer | sí | sí | sí |
| Crear o editar dentro de tus carpetas de trabajo | pide aprobación | sí | sí |
| Mover o renombrar dentro | pide aprobación | sí, salvo si sobrescribe | sí |
| Borrar o sobrescribir | aprobación estricta | aprobación estricta | sí |
| Cambiar algo fuera de tus carpetas de trabajo | aprobación estricta | aprobación estricta | sí |
| Ejecutar comandos o scripts | vista previa + aprobación | vista previa + aprobación | sí |
| Enviar contenido sensible a la nube | vista previa + aprobación | vista previa + aprobación | sí |

Cámbialo con `/permissions ask|accept_edits|automatic` o desde el selector del
Desktop.

> **Automático omite las aprobaciones ordinarias.** Conserva los controles
> obligatorios de aislamiento, política cloud y herramientas MCP externas. Al
> activarlo verás una advertencia reforzada (borrado irreversible, daño al sistema,
> credenciales y envío a la nube) que se confirma una vez por conversación. No
> salta los permisos del sistema operativo. Úsalo solo en carpetas en las que
> confíes por completo.

## Aprobaciones

Cuando Nexo necesita tu permiso, la acción queda pendiente y te lo dice:

- `/approve` aprueba, `/deny` rechaza y `/cancel` descarta la misión o acción.
- **Aprobación estricta:** para acciones delicadas tienes que escribir un texto
  exacto, por ejemplo `git push`. Nunca se rellena solo.
- Salvo en el modo Automático, siempre piden aprobación, aunque la misión sea
  autónoma: tocar `.env`, credenciales, workflows de CI o scripts ejecutables;
  borrar, mover o renombrar archivos; instalar dependencias o usar la red; y
  comandos git que cambian el repositorio (`add`, `commit`, `stash`, `checkout`,
  `push`, `merge`). Otros subcomandos git que reescriben historia, como `rebase` o
  `reset`, no están permitidos.
- Lo que Nexo puede hacer sin preguntar en una misión autónoma se limita a leer,
  listar, buscar, consultar el inventario, ejecutar los tests del proyecto y
  preparar previsualizaciones de cambios.

## Comandos y su nivel de riesgo

| Clase | Ejemplos | Por defecto |
|---|---|---|
| Solo lectura | `git status`, `git log`, `pip list` | automático |
| Tests reconocidos | `python -m pytest` dentro del proyecto | automático, con entorno saneado |
| Escritura git | `git add` | confirmación |
| Escritura git crítica | `git commit`, `git push`, `git merge`, `git stash`, `git checkout` | confirmación estricta |
| Herramientas de build | `pip install`, `npm install`, `make` | confirmación |
| Destructivos | `rm -rf`, `chmod -R 777` | confirmación estricta |

Crear archivos sensibles (`.env*`, `.github/workflows/*`, `*.ps1`, `*.bat`,
`*.cmd`) siempre pasa a confirmación estricta.

## Repositorios de terceros

**Ejecutar los tests de un repositorio es ejecutar su código.** Para repos que no
son tuyos usa el perfil `untrusted_repo`:

```powershell
$env:NEXO_RISK_PROFILE = "untrusted_repo"
```

El aislamiento puede usar un contenedor Docker o Podman con la imagen local
configurada (`python:3.12-slim` por defecto; Nexo nunca la descarga solo),
WSL2 con bubblewrap en Windows o bubblewrap nativo en Linux. Sin un tier real,
`untrusted_repo` exige aprobación; con uno, ciertos tests reconocidos pueden
autoaprobarse. `nexo product-check` te dice qué aislamiento hay disponible.

## Deshacer cambios

- **Último cambio:** los parches gestionados conservan una copia previa e intentan
  revertirse ante fallos de aplicación o validación. Los tests pueden omitirse por
  política y la reversión puede fallar. Restaurar tras reiniciar requiere snapshots
  disponibles. Esto no deshace efectos de comandos arbitrarios.
- **Restaurar un patch tras reiniciar (opt-in):** con `NEXO_PATCH_SNAPSHOTS=1`,
  Nexo guarda una copia exacta de cada archivo antes de cambiarlo, solo en tu
  equipo. La herramienta `restore_patch` (con aprobación y verificación de hash)
  revierte ese patch. Los snapshots viven en
  `.nexo_data/<project-id>/patch_records/snapshots/`; para limpiarlos, borra esa
  carpeta (no la de todo el proyecto).
- **Git sigue siendo tu red de seguridad:** trabaja en una rama o en un worktree
  gestionado (`/worktrees create`).

## Red (herramientas web)

- La red está **apagada** en cada conversación. Se enciende con `/web docs` (documentación oficial y
  registros de paquetes PyPI/npm) o `/web todo` (además páginas arbitrarias y búsqueda). `/web off` la
  vuelve a apagar y `/web` sin argumentos muestra el estado.
- Es un permiso de la conversación, no una aprobación por llamada: con la red apagada el modelo ni siquiera
  ve las herramientas web. `privacy_strict` las bloquea siempre, también con `/web todo`.
- Lo que vuelve de la web es **contenido no confiable**: se limpia (sin scripts ni texto oculto), se delimita
  como dato y se marcan las frases que parecen instrucciones. Además, **en el mismo turno en que entra contenido
  web, Nexo no ejecuta comandos, borrados ni movimientos**: el turno se detiene y te dice qué se pidió; si lo
  quieres, pídelo en un mensaje nuevo. Las ediciones y las pruebas siguen tu modo de permisos.
- Cada consulta ejecutada queda en `web_audit.jsonl` con sus citas.

## Nube y credenciales

- Por defecto todo es local. La nube solo se usa si la configuras y la permites
  (`NEXO_ALLOW_CLOUD_FALLBACK=1`), y Nexo pide confirmación antes de cada envío
  mostrando qué se envía y a quién. El modo Automático puede omitir esa aprobación
  ordinaria; siguen aplicándose los controles obligatorios de seguridad y política cloud.
- Las claves de API usan DPAPI en Windows o un llavero disponible en Linux/macOS
  con el extra `[keyring]`. Sin almacén seguro, guardarlas falla salvo opt-in con
  `NEXO_ALLOW_FILE_CREDENTIALS=1` al archivo reversible, sin cifrado. Siempre se
  muestran enmascaradas. Gestiónalas con `/keys` o en el Desktop.

Más en [Datos y privacidad](data-and-privacy.md).

**Para desarrolladores:** el modelo completo, con sus límites conocidos, está en
[security-model.md](../security-model.md) y la matriz exacta en
[contracts/conversation-filesystem.md](../contracts/conversation-filesystem.md).
