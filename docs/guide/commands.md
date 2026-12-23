# Referencia de comandos

🌐 **Español** · [English](commands.en.md)

No necesitas comandos para trabajar con Nexo: basta con describir lo que quieres.
Los comandos sirven para controlar el estado, los permisos y la configuración.

## Comandos de la terminal (`nexo …`)

| Comando | Para qué |
|---|---|
| `nexo run` | Abre Textual con TTY y `nexo[tui]`; sin ellos termina con código 2. Con `--daemon` o `--http-port` aloja servicios siempre sin entrada interactiva. Admite `--tick-interval N` con `--daemon` |
| `nexo ui` | Fuerza la cara de terminal a pantalla completa (extra `[tui]`) |
| `nexo doctor` | Diagnóstico del entorno y los backends (`--json`, `--strict`) |
| `nexo demo` | Demo de extremo a extremo sin modelo ni red (`--decision approve\|reject`, `--json`, `--out DIR`) |
| `nexo product-check` | Comprobación reproducible del producto local (`--json`, `--strict`, `--out DIR`) |
| `nexo init` | Crea `NEXO.md` en el proyecto si no existe |
| `nexo exec "<objetivo>"` | Un turno sin interacción y con resultado estable (`--workspace`, `--mode`, `--effort`, `--permission`, `--web`, `--timeout`, `--json`) |
| `nexo status` | Estado legible del runtime de la conversación que usan `run` y `ui`, con su identidad (`--json` para JSON) |
| `nexo license [status\|activation\|import\|clear]` | Licencia local (por defecto, Free) |
| `nexo repos [list\|register <ruta>]` | Lista o registra repositorios activos |
| `nexo skills [list\|info\|verify\|enable\|disable\|install\|remove]` | Catálogo de Skills declarativas |
| `nexo extras [list\|install\|verify\|remove\|rollback]` | Bundles opcionales con integridad verificada |
| `nexo update [check\|apply\|rollback]` | Aplica releases locales con checksum y rollback |
| `nexo project [export\|import]` | Exporta e importa paquetes portables versionados (`nexo.project_export/1`) con vista previa, exclusiones por defecto y reautorización |
| `nexo bridge` | Sidecar interno del Desktop (no es interactivo) |
| `nexo beta-check` | Nombre heredado de `product-check` |

Opciones generales: `--setup-model` (asistente de modelos, sola), `-h`/`--help` y
`-V`/`--version`. Si la terminal no encuentra `nexo`, usa `python -m nexo.cli <comando>`
desde la raíz del repositorio.

### Códigos de salida

- `nexo doctor`: `0` si no hay fallos críticos (los avisos opcionales, como
  Ollama apagado, no cuentan); `2` si hay `FAIL`. Con `--strict`, un aviso
  bloqueante devuelve `1`.
- `nexo product-check`: estricto por defecto; un aviso bloqueante devuelve `1` y
  un fallo `2`. Escribe su reporte en `.test_tmp/product-check/` salvo `--out`.
- `nexo exec`: `0` turno completado; `1` fallo, bloqueo o tiempo agotado; `2` hace falta tu
  aprobación (herramienta, patch o acción) o la guarda de contaminación web detuvo un comando;
  `3` error de uso o de entorno (flags inválidos, workspace inexistente, sin modelo). No hay
  aprobaciones interactivas: lo pendiente se devuelve en el resultado. Con `--json` stdout es
  solo un JSON `nexo.exec/1` (también ante errores de uso) y el progreso va a stderr. El diff sale
  de una foto del workspace antes y después del turno, no del registro de parches. `--permission
  automatic` equivale a aceptar la advertencia reforzada: úsalo solo en carpetas de plena confianza.
  `egress_policy` informa de la política de modelos, el nivel web efectivo y el modo de sandbox.
  La certificación de red requiere medición externa.
- `nexo demo`: `0` tanto con `approve` como con `reject` (las dos son
  demostraciones correctas). Para comprobar la rama en CI, usa `--json` y lee
  `.decision`.
- `nexo project`: `0` en éxito; `1` en paquete corrupto, traversal, symlink, hash inválido, límite superado o destino no limpio (restaurando estado previo); `2` en argumentos inválidos. El subconjunto interoperable cubre `NEXO.md`, `.nexo/rules/*.md`, `preferences.json` (siempre forzado a `local_only`/`ask`), `skills_refs.json`, `hooks_refs.json` (siempre `approved=false`, reautorización obligatoria), y opt-in explícito con `--include-memory` / `--include-checkpoints` redactados; nunca exporta memoria cruda, prompts, cuerpos de herramientas, bases de datos, credenciales, concesiones ni aprobaciones pendientes.

### Cuatro ejemplos probados de `nexo exec` (`nexo.exec/1`)

1. **Lectura / explicación sin cambios en el workspace (salida `0`):**
   ```bash
   nexo exec "resume README.md sin editar archivos" --workspace . --mode explicacion --permission ask --web off --json
   ```
2. **Edición aprobada explícitamente (`accept_edits`, salida `0`):**
   ```bash
   nexo exec "actualiza nota.txt" --workspace . --mode programacion --permission accept_edits --web off --json
   ```
3. **Denegación / bloqueo sin aprobación previa (`ask` bloqueando escritura, salida `2` con `needs_approval`):**
   ```bash
   nexo exec "edita nota.txt" --workspace . --mode programacion --permission ask --web off --json
   ```
4. **Reanudación sobre una conversación existente (`--conversation`, salida `0`):**
   ```bash
   nexo exec "continua con la verificacion" --conversation <conversation_id> --workspace . --permission ask --web off --json
   ```

## Comandos de la conversación (`/…`)

Escríbelos en la terminal, el Desktop o la Console. `/help` muestra la lista
completa y actual.

### Control

| Comando | Para qué |
|---|---|
| `/status` | Estado actual: misión activa, aprobaciones pendientes, runtime y esfuerzo |
| `/approve [id] [token]` | Aprobar una acción sensible pendiente |
| `/deny` | Rechazar la aprobación pendiente |
| `/cancel` | Cancelar la misión o acción pendiente |
| `/effort [none\|low\|medium\|high\|xhigh]` | Profundidad del siguiente turno (`--global` o `--project` para cambiar el valor por defecto) |
| `/permissions [ask\|accept_edits\|automatic]` | Ver o cambiar el modo de permisos de la conversación |
| `/web [off\|docs\|todo]` | Ver o cambiar el permiso de red de la conversación (apagado por defecto) |
| `/help` | Catálogo de comandos |

### Proyecto y archivos

| Comando | Para qué |
|---|---|
| `/working-directories` | Ver las carpetas activas de la conversación |
| `/add-working-directory <ruta>` | Añadir una carpeta sin abrirla como proyecto |
| `/open-as-project <ruta>` | Abrir una carpeta como proyecto (activa índice, RAG e instrucciones) |
| `/roots` | Listar los volúmenes locales disponibles |
| `/search-files <consulta>` | Buscar archivos sin cambiar de proyecto |
| `/read-file <ruta>` | Leer o extraer un archivo autorizado |
| `/cancel-search <id>` | Cancelar una búsqueda en curso |
| `/init` | Crear `NEXO.md` sin sobrescribir uno existente |

### Misiones y git

| Comando | Para qué |
|---|---|
| `/mission new <objetivo>` | Crear una misión (`--model`, `--effort`, `--worktree <nombre>`) |
| `/mission diff <id>` / `/mission report <id>` | Ver el diff propuesto o el reporte |
| `/mission fork <id> --worktree <nombre>` | Repetir una misión en otro worktree |
| `/mission subagents <id> [--roles reviewer,architect]` | Delegar en subagentes aislados. Por defecto usa `reviewer`. `/mission help` lista los roles válidos. Un rol desconocido cancela todo el despacho. Una salida JSON inválida tras el reintento se indica como `invalid_json_output`. |
| `/mission subagent-apply <id> <delegation_id> <task_id> [digest] [token]` | Integra una propuesta en staging con un recibo acreditado por `/mission subagent-review`. Cuando la política requiere aprobación, muestra una vista previa y el SHA-256 de la propuesta. Repite el comando con ese valor y, para una aprobación estricta, con el token solicitado. Si la base cambia, la aplicación se bloquea. |
| `/mission pr <id>` | Generar un borrador de PR local (sin enviar nada) |
| `/mission cleanup <id>` | Preparar la limpieza del worktree de una misión terminada |
| `/mission models` | Alias de modelo y niveles de esfuerzo válidos |
| `/worktrees [list\|create\|remove]` | Listar o preparar worktrees gestionados |

### Modelos y credenciales

| Comando | Para qué |
|---|---|
| `/model [status\|doctor\|benchmark\|set\|advanced]` | Ver o configurar el backend de modelo |
| `/keys [set\|test\|delete] [nombre]` | Gestionar credenciales cloud (siempre enmascaradas) |
| `/license [status\|activation\|import\|clear]` | Ver o importar la licencia local |

### Herramientas y extensiones

| Comando | Para qué |
|---|---|
| `/tool <nombre> [JSON]` | Ejecutar una herramienta gobernada (las que modifican devuelven una vista previa) |
| `/approve-tool <id> [token]` / `/deny-tool <id>` | Aprobar o rechazar esa vista previa |
| `/tools status` | Estado del registro de herramientas |
| `/skills …` | Descubrir y verificar Skills declarativas |
| `/extras …` | Instalar, consultar y retirar extras opcionales |
| `/plugins` | Descubrir plugins locales sin ejecutarlos |
| `/mcp [approvals\|approve\|deny] [id]` | Aprobaciones de peticiones MCP |
| `/proc [start\|list\|status\|logs\|stop]` | Procesos locales de larga vida (servidores de desarrollo, watchers) |
| `/compact [foco]` | Compacta la conversación en un resumen estructurado (objetivo activo, archivos leídos/modificados, decisiones y errores pendientes) con el modelo local; el historial visible se conserva, solo cambia lo que ve el modelo. Si el modelo falla no se cambia nada |

### Diagnóstico

| Comando | Para qué |
|---|---|
| `/doctor [--json]` | Diagnóstico técnico local |
| `/dream-status` | Estado de la consolidación de memoria |

## Comandos retirados

Comandos antiguos como `/open`, `/run`, `/patch`, `/apply`, `/jobs` o `/mode` ya
no ejecutan nada: Nexo responde con una orientación para pedirlo en lenguaje
natural, por ejemplo *"Ya no necesitas abrir archivos manualmente. Indica que
quieres revisar o corregir, y leere los archivos necesarios."*
