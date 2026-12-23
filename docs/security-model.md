# Modelo de seguridad y confianza del workspace

🌐 **Español** · [English](security-model.en.md)

Este documento describe, de forma honesta, qué garantías ofrece (y cuáles **no**)
la ejecución de comandos en Nexo. Reemplaza cualquier afirmación previa de que
`SANDBOX` implica un sandbox real.

La frontera renderer/main/sidecar se documenta en la [lista de controles de seguridad del Desktop](desktop-security.md).

## 1. Clases de riesgo de ejecución

Los modos EXPLORE, PLAN y REVIEW añaden un límite por turno/job: bloquean
mutaciones, comandos, tests, reparaciones y cambios de alcance. El límite también
se aplica a llamadas directas a los servicios de mutación, patch y comandos; una
aprobación no lo amplía. Las lecturas estructuradas y propuestas siguen disponibles,
y la evidencia interna de Nexo puede persistirse. Los jobs derivados conservan el
límite tras reinicio; los workers de subagentes lo heredan. Contextos concurrentes
no comparten un flag mutable. Esto no constituye aislamiento de SO.
Planes, patches y comandos pendientes conservan ese origen; una confirmación
posterior no lo borra. Ejecutarlos exige una nueva selección de Construir,
Depurar o Autónomo, que conserva los gates normales de aprobación y riesgo.

| Clase            | Significado                                                                 | Auto-aprobación por defecto |
|------------------|-----------------------------------------------------------------------------|-----------------------------|
| `READ_ONLY`      | Lectura sin efectos (git status/log/diff, pip list, ollama list, --version) | sí                          |
| `TEST_EXECUTION` | Perfil de test reconocido (`python -m pytest|unittest`) con entorno saneado  | sí (acotado)                |
| `SANDBOX`        | **Etiqueta heredada.** NO es aislamiento de SO. Solo allowlist + env saneado | sí (compat)                 |
| `SHELL_SAFE`     | Script `.py` del proyecto (código arbitrario)                                | no (confirm)                |
| `SHELL_BUILD_TOOL` | pip/npm/make (recetas/paquetes arbitrarios)                               | no (confirm/confirm_strict) |
| `SHELL_GIT_WRITE`| git add/commit/push/merge/checkout/stash                                    | no (confirm/confirm_strict) |
| `SHELL_UNSAFE`   | Patrones destructivos (`rm -rf`, `dd if=`, `chmod -R 777`)                   | no (confirm_strict)         |

> **`SANDBOX` no es un sandbox.** No aísla filesystem, red, procesos hijos ni
> secretos. Es una etiqueta de compatibilidad. La protección real es la
> combinación de: (a) allowlist de ejecutables del `SafeShellRunner`,
> (b) bloqueo de operadores de shell / redirecciones, (c) confinamiento de rutas
> al workspace, y (d) entorno saneado en ejecuciones automáticas.

## 2. Ejecución de tests por el agente (`run_tests`)

- **Único camino auto-aprobado de comando libre:** un perfil de test reconocido,
  es decir `python -m pytest|unittest` con flags y rutas-objetivo **dentro del
  proyecto**. Se clasifica como `TEST_EXECUTION`.
- **Cualquier otro comando** pasado a `run_tests(command=...)` (git, pip, npm,
  make, scripts `.py` arbitrarios) **conserva su clase de riesgo real** y exige
  confirmación/`ApprovalGrant`. `prepare_test_command` **nunca** relaja la
  decisión calculada por `prepare_command`.
- La suite interna post-patch (`prepare_internal_test_action`) usa el framework
  detectado del proyecto, no un comando controlado por el modelo. Si es un perfil
  de test reconocido se clasifica como `TEST_EXECUTION`, igual que `run_tests`.
  Cuando la política exige aprobación (`untrusted_repo`, `strict`, `read_only`),
  la verificación post-patch **no ejecuta** los tests: devuelve `SKIP` con el
  motivo y los tests se lanzan con `run_tests` y su aprobación. Aprobar un patch
  no aprueba ejecutar el código del repositorio.
- **Re-clasificación antes de ejecutar:** `SafeShellRunner.execute` vuelve a
  clasificar toda acción auto-aprobada justo antes de lanzar el subproceso y
  **falla cerrado** si el `argv` real ya no es auto-aprobable (defensa TOCTOU).

## 3. Saneamiento de entorno

Las ejecuciones **del agente** (origin `agent`: tests, suite post-patch y los
comandos de `run_safe_command`, cuya clasificación de riesgo sigue siendo la
estricta de usuario) **nunca heredan el entorno completo** del proceso padre:

- Se construye un entorno mínimo por **allowlist** (`PATH`, `TEMP`, `SYSTEMROOT`,
  rutas de usuario/programa…).
- Se eliminan, por defensa en profundidad, claves que parezcan secretos:
  `TOKEN`, `SECRET`, `KEY`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, `API`, `AUTH`,
  `PRIVATE`.
- `cwd` se confina a la raíz del proyecto.
- Hay `timeout` obligatorio en todo subproceso.

Los comandos **que escribe el usuario** (por ejemplo `/proc` o la ejecución desde
la consola) conservan el comportamiento previo: heredan el entorno salvo que se
pase un `env` explícito.

Las herramientas genéricas del agente (`run_command`, `run_tests` y
`run_read_only_command` vía `RunCommandService`, y los diagnósticos `tsc`/`pyright`)
necesitan el entorno de desarrollo del usuario (`JAVA_HOME`, `GOPATH`…): reciben
el entorno heredado **sin** las claves con aspecto de secreto (mismas marcas que
arriba), no el entorno mínimo.

### Límites conocidos (honestidad)

- Sin un tier de aislamiento real (sección 4) **no** hay aislamiento de red ni de
  filesystem fuera del confinamiento de `cwd`/rutas. Un test malicioso podría leer
  ficheros del proyecto o abrir red.
- En Windows, `SafeShellRunner` intenta lanzar lo que el agente ejecuta en el host en
  un **Job Object** (acota los procesos activos, 256 por defecto; la memoria solo si
  fijas `NEXO_SANDBOX_MEMORY`); `RunCommandService` no lo aplica actualmente. No
  existe una garantía global contra procesos huérfanos ni un límite global de
  procesos. El Job Object **no aísla disco ni red**, así que por sí solo no permite
  ejecutar un repositorio no confiable.
- En POSIX el grupo de procesos y su `kill tree` son best-effort.
- Por tanto: **ejecutar tests de un repositorio = ejecutar código arbitrario de
  ese repositorio**, salvo dentro de un tier real.

## 4. Modelo de confianza y tiers de aislamiento

- **Repos confiables** (los del propio usuario): la auto-ejecución de perfiles de
  test es aceptable bajo perfiles de riesgo permisivos.
- **Repos no confiables** (clonados, de terceros, con tests de origen externo):
  trátalos con el perfil de riesgo **`untrusted_repo`** (o `read_only`/`strict`),
  donde incluso `TEST_EXECUTION` y los build tools exigen confirmación. Revisa
  `README`, comentarios y Makefile/package.json antes de permitir build tools o
  tests automáticos (vector de *prompt injection* y de tests maliciosos).
- **Estado de aislamiento honesto** (`nexo/execution_isolation.py`):
  `ExecutionIsolation.detect()` reporta `kind="none"` / `is_real=False` en una
  instalación estándar de Windows/POSIX: NO hay aislamiento de SO por defecto.
  `nexo doctor`, Desktop (Ajustes → Ejecución) y `SafeShellRunner.isolation_status()`
  lo exponen. Elegir un modo o un proveedor nunca activa un tier que no existe.

### Los tres tiers

`NEXO_SANDBOX_PROVIDER=auto` (por defecto) elige el más fuerte disponible, en este
orden; también puede fijarse (`container`, `docker`, `podman`, `wsl2`, `bwrap`, `none`;
`vm` reservado).

1. **Contenedor (Docker o Podman).** Real si el motor existe **y** la imagen local
   (`NEXO_SANDBOX_IMAGE`, por defecto `python:3.12-slim`) ya existe: Nexo nunca hace
   `pull`. Se ejecuta con `--network none`, `--cap-drop ALL`,
   `--security-opt no-new-privileges`, `--pids-limit 256`, `--memory 2g`, `--cpus 2`
   (`NEXO_SANDBOX_PIDS_LIMIT`/`MEMORY`/`CPUS`), `HOME`/`TMP`/caché efímeros y el
   workspace en `/workspace`. `.git/hooks`, `.git/config` y la carpeta de datos de
   Nexo se montan en solo lectura cuando existen. Cada contenedor lleva `--name` y se
   retira con `rm -f` tras un timeout, una cancelación o `/proc stop`: matar el cliente
   `docker run` no lo detiene. Con `NEXO_SANDBOX_SESSION=persistent` se reutiliza un
   contenedor por proyecto o worktree (`exec` por comando; se descarta tras un timeout
   y al retirar el worktree); por defecto es un contenedor por comando.
2. **WSL2 con bubblewrap (Windows).** Real solo si la sonda confirma que la distro
   tiene `bubblewrap` y puede crear namespaces de usuario. Nexo traduce las rutas
   (`C:\x` → `/mnt/c/x`) y ejecuta `wsl.exe --exec bwrap --unshare-all …`: dentro solo
   se ve el workspace (los demás discos de Windows y el home no existen), con entorno
   limpio y sin red. **Sin bubblewrap, WSL2 comparte los discos de Windows y la red:
   se informa pero nunca se usa para código no confiable** (`sudo apt install
   bubblewrap`).
3. **bubblewrap nativo (Linux).** El mismo perfil que WSL2, sin `wsl.exe`.

### Cuándo se aísla (`NEXO_SANDBOX_MODE`)

- **`untrusted_only` (por defecto):** lo que lanza el agente (tests, scripts `.py`,
  `pip`/`npm`/`make`, comandos de la herramienta `run_command`, diagnósticos
  `tsc`/`pyright`, procesos de fondo) corre dentro del tier **solo** en repos con
  perfil `untrusted_repo`. Un repo de confianza no cambia de comportamiento por tener
  Docker instalado.
- **`auto`:** corre dentro siempre que haya un tier real; sin él, un repo de confianza
  sigue en el host.
- **`strict`:** trata **todo** repo como no confiable respecto al aislamiento: dentro
  del tier real y, sin él, el agente no ejecuta nada sin aprobación (fail-closed).

### Ejecutar en tu equipo lo que apruebas (`NEXO_SANDBOX_HOST_ON_APPROVAL`)

Opt-in explícito, desactivado por defecto (Desktop: Ajustes → Ejecución → «Ejecutar en mi
equipo lo que apruebo», con confirmación). Cuando está activo, lo que **un humano aprobó
a mano** corre en tu equipo aunque haya un tier real: pierde el aislamiento de disco, red y
entorno, bajo tu responsabilidad. Lo que Nexo ejecuta **sin** aprobación (perfiles de test
auto-aprobados, diagnósticos, procesos de fondo) sigue dentro del tier. No elude el
fail-closed: sin tier real, un repo no confiable sigue pidiendo aprobación.

### Fail-closed

- Mientras no haya tier real, bajo el perfil `untrusted_repo` (o el modo `strict`)
  correr tests/scripts del repo NUNCA se auto-aprueba y la verificación post-patch
  devuelve `SKIP` en vez de ejecutarlos (defensa en profundidad, además de la política
  de riesgo).
- **Alcance (informe #25 y Ola 6):** la regla se aplica en TODAS las fuentes de
  ejecución del runtime: `SafeShellRunner`, `RunCommandService` (incluido el bypass por
  modo de permisos y lo aprobado por el humano), procesos de fondo `/proc` y
  diagnósticos LSP; las lecturas git van endurecidas contra ganchos del repo
  (`core.fsmonitor`, `diff.external`, textconv) sin `GIT_*` heredado.
  `scripts/check_architecture.py` bloquea `import subprocess` fuera del allowlist
  ratchet. Los extras y módulos sin caller productivo siguen fuera de ese perímetro.

### Cómo se configura

Desktop: Ajustes → Ejecución → Aislamiento de ejecución (`isolation.get`/`isolation.set`
en el [contrato del bridge](contracts/desktop-bridge.md)). Se guarda en
`<carpeta de datos>/isolation.json` y se aplica al arrancar el sidecar. El modo y la
sesión surten efecto al instante; el proveedor, la imagen y los límites piden reiniciar.
Una variable `NEXO_SANDBOX_*` ya definida en el entorno prevalece al reiniciar sobre lo
guardado. Con CLI o HTTP se usan las variables de entorno. `python scripts/smoke_sandbox.py`
prueba contra el tier real de tu máquina que el aislamiento de verdad aísla.

## 5. Modos de permiso de la conversación

La matriz `ask` / `accept_edits` / `automatic` (ver
[`contracts/conversation-filesystem.md`](contracts/conversation-filesystem.md))
se aplica encima de las clases de riesgo:

- `ask` (por defecto) y `accept_edits` mantienen las aprobaciones de esta página.
- `automatic` **omite las aprobaciones ordinarias** de Nexo; conserva los controles
  obligatorios de aislamiento, política cloud y herramientas MCP externas. Se activa
  con una advertencia reforzada que se confirma una vez por conversación (borrado
  irreversible, daño al sistema, credenciales y envío a la nube). No elude
  permisos del sistema operativo, políticas administrativas ni credenciales
  ausentes. Úsalo solo en carpetas y repos de plena confianza.

### Red y contenido web

- **Permiso por conversación** (`/web off|docs|todo`, apagado por defecto). Sin permiso la herramienta no se
  anuncia al modelo y, si se invoca, responde que la red está desactivada y el turno sigue. `privacy_strict`
  bloquea siempre. `NetworkPolicy` sigue mandando (hosts de documentación oficial, `official_docs_only`).
- **Las cuatro herramientas son internas**: `risk_class=READ_ONLY`, `http_exposed=false`; ni `/tools/<n>/run`
  ni el discovery MCP las publican. Los subagentes no las reciben.
- **El fetcher real solo llega a Internet pública**: rechaza `localhost`, redes privadas, enlace-local
  (metadatos de nube), CGNAT y nombres que resuelvan a cualquiera de ellas; los redireccionamientos solo se
  siguen dentro del mismo origen. Los tipos no textuales (PDF, imágenes, binarios) se rechazan.
- **Contenido no confiable**: el HTML se convierte a texto (sin `script`, `style`, `nav`, `svg`, `iframe` ni texto
  oculto: `hidden`, `aria-hidden`, `display:none`, `font-size:0`…); el resultado va en un bloque con
  delimitadores de nonce por llamada; se neutralizan delimitadores y marcadores de rol, se eliminan caracteres
  invisibles y se **marcan** (sin borrar) frases imperativas ES/EN. Es reducción de riesgo, no garantía.
- **Guarda de contaminación** (`NEXO_WEB_TAINT_GUARD`, activa por defecto): tras una herramienta web con éxito,
  `run_command`, `delete_path`, `move_path`, `rename_path`, `add_working_directory` y `open_as_project` no se
  ejecutan en ese turno aunque el modo de permisos lo autorizara; el turno termina con un mensaje que dice qué
  se pidió. **Límite conocido:** las ediciones de archivos y `run_tests` siguen el modo de permisos; ejecutar
  pruebas tras editar con contenido web en el turno ejecuta código del repositorio.

## 6. Qué NO afirmamos

- Solo afirmamos aislamiento real cuando el tier detectado y aplicado al comando
  aísla el filesystem y la red: contenedor, WSL2 con bubblewrap o bubblewrap nativo
  con namespaces funcionales. Elegir un proveedor no basta; los límites de cada
  tier se describen arriba.
- No afirmamos ese aislamiento para comandos que se ejecutan en el host, incluido
  el opt-in explícito `NEXO_SANDBOX_HOST_ON_APPROVAL`, ni para WSL2 sin un wrapper
  validado. Los Job Objects solos no aíslan archivos ni red.
- El aislamiento permite escribir en el workspace, salvo rutas protegidas; no
  garantiza conservar los archivos del proyecto ni deshacer efectos de comandos
  arbitrarios.
- No afirmamos que ejecutar tests sea seguro por defecto en repos no confiables.
