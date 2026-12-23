# Arquitectura de Nexo

🌐 **Español** · [English](architecture.en.md)

Referencia técnica de cómo está construido Nexo por dentro: superficies, ciclo de
un turno, runtime de misiones, recuperación de contexto, persistencia y mapa del
código. Para usar Nexo no necesitas leer esto; empieza por la
[guía de inicio](guide/getting-started.md).

## Visión general

Nexo es un runtime agéntico local-first escrito en Python (paquete `nexo/`). Todas
las caras de usuario hablan con el mismo motor y respetan las mismas políticas:

```text
 Desktop (Electron) ──NDJSON stdio──┐
 Terminal (TUI Textual) ────────────┤
 Console web y dashboard ──HTTP─────┼──►  motor de Nexo  ──►  proveedores de modelo
 API HTTP local (loopback) ─────────┤     (turnos, misiones,    (Ollama, llama.cpp,
 Editores (MCP stdio) ──────────────┘      herramientas,         OpenAI-compatible,
                                           riesgo, memoria)      Anthropic)
```

- **Una sola política de permisos.** `PermissionModePolicy` aplica la misma matriz
  `ask` / `accept_edits` / `automatic` en chat, runtime, herramientas, Desktop,
  CLI, HTTP y MCP (ver
  [contracts/conversation-filesystem.md](contracts/conversation-filesystem.md)).
- **Riesgo antes de actuar.** Toda acción se clasifica por clase de riesgo y pasa
  por aprobación cuando corresponde ([security-model.md](security-model.md)).
- **Evidencia.** Las herramientas registran evidencia redactada; las misiones solo
  se cierran con observaciones que respalden el objetivo.
- **Local por defecto.** La nube, GitHub y la red real son opt-in, con política y
  aprobación.

## Superficies

| Superficie | Entrada | Contrato |
|---|---|---|
| CLI | `nexo` (`nexo/cli.py`) | [guide/commands.md](guide/commands.md) |
| Terminal unificada | `nexo run` / `nexo ui` (`terminal_face*.py`, `tui.py`) | [guide/terminal.md](guide/terminal.md) |
| API HTTP local | `nexo run --http-port` (`http_server.py`, `http_routes_*.py`) | [contracts/local-http.md](contracts/local-http.md) |
| Console web y dashboard | `GET /console`, `GET /dashboard` (`console_web.py`, `dashboard.py`) | [guide/console.md](guide/console.md) |
| Desktop | sidecar `nexo bridge` (`nexo/bridge/`) | [contracts/desktop-bridge.md](contracts/desktop-bridge.md) |
| MCP | `python -m nexo.mcp_server` | [contracts/integrations.md](contracts/integrations.md) |

MCP y HTTP corren en procesos separados y comparten estado por archivos; ver
[mcp-http-contract.md](mcp-http-contract.md).

## Ciclo de un turno

Antes de consultar al modelo, Nexo:

1. actualiza el índice del proyecto de forma incremental;
2. clasifica la intención con un router ligero;
3. decide si puede responder sin modelo o si necesita recuperar contexto;
4. recupera los archivos y fragmentos más relevantes;
5. construye una estrategia local de ejecución y la salida esperada;
6. corre una reflexión previa local para validar evidencia y riesgos;
7. arma un paquete de contexto con resumen del proyecto, carpetas clave y
   fragmentos exactos;
8. si `deep_analysis_enabled` está activo y la tarea lo requiere, hace un
   análisis profundo antes de la llamada final;
9. valida el presupuesto total de tokens antes de llamar al modelo;
10. valida la respuesta y, si detecta fallos, genera una auto-revisión;
11. ejecuta el safety monitor antes de habilitar un patch o una acción.

El `LearningProfile` ajusta este flujo con datos persistidos:
`module_risk_scores` (prioriza módulos con historial de revisiones, rollback o
fallos), `regression_flags`, `intent_weight_overrides` y preferencias como
`prefer_dependencies_early`, `prefer_compact_responses`,
`prefer_applicable_diffs` y `prefer_cloud_for_tasks`.

Si `show_reasoning` está activo en la sesión, la respuesta incluye un bloque
`<reasoning_phase>` con interpretación, archivos leídos, estrategia e
iteraciones, sin volcar el contenido de los archivos.

### Contrato de `reasoning_effort`

| Nivel | Cuándo | `max_loop_iterations` |
|---|---|---|
| `none` | respuesta determinista por regla | 0 |
| `low` | consulta corta sin recuperación | 1 |
| `medium` | consulta técnica general o búsqueda de código | 2 |
| `high` | `fix_request`, `stack_trace_o_error`, `analisis_estructural` | 3 |
| `xhigh` | consulta larga o zona de riesgo histórico alto | 4 |

`xhigh` mantiene la profundidad primaria del BFS de dependencias en 3, como
`high`, para evitar explosiones de contexto. Lo que aumenta es `max_files` y la
prioridad de módulos de riesgo; solo puede activar una expansión acotada hasta
profundidad 4 cuando la investigación profunda lo justifica. `/effort high` lo
fuerza para el siguiente turno.

### Capa agéntica por turno

Además del runtime persistente, Nexo ejecuta un *prepass* agéntico acotado antes
de la respuesta principal cuando el `reasoning_effort` lo permite:

1. construye un `AgentGoal` desde la interpretación, la ruta, la estrategia, la
   memoria de aprendizaje y la recuperación;
2. genera un plan determinista con `AgentPlanner`;
3. ejecuta una o dos acciones de baja fricción con `ActionRegistry`;
4. guarda observaciones truncadas y redactadas;
5. persiste `AgentRuntimeState` en `state.json` y `workflow_trace.jsonl`;
6. entrega el contexto observado al ciclo de respuesta normal.

Las acciones de escritura solo preparan un `PendingPatch`; la aplicación ocurre
desde la misión con snapshot, verificación y rollback. Si el prepass y el
`ResponseCycle` producen patch en el mismo turno, gana el del `ResponseCycle` y el
artefacto `persistent_job_bridge` marca `patch_conflict=true`. El adaptador entre
ambos mundos está en [contracts/action-bridge.md](contracts/action-bridge.md).

### Loop nativo de tools del turno

Cuando el alias resuelve a un proveedor con tools nativas, el turno puede entrar
a un `TurnToolLoop`: cada paso es una llamada normal de modelo con un manifiesto
congelado de tools, las observaciones llegan redactadas y acotadas, y el ciclo
termina en `approval_required` (nunca autoaprueba) si una herramienta exige
confirmación humana.

- **Exposición por modo**: las tools declaran `allowed_in_modes` en vocabulario
  de misión (`BUILD`/`DEBUG`/...). El seam traduce el modo conversacional en
  español: `programacion` → `BUILD` y `depuracion` → `DEBUG`; el resto de modos
  solo anuncia tools de lectura. Anunciar no es ejecutar: los permisos
  centrales (`ask`/`accept_edits`/`automatic`) y el backstop de superficies
  externas siguen decidiendo si la herramienta corre o corta el turno.
- **Lectura por ventana**: `read_file` acepta `start_line`/`end_line`
  (1-based, inclusivas) y devuelve las líneas numeradas con el total del
  archivo; si la lectura sin rango se trunca, el pie sugiere usar la ventana.
  En archivos `.py`, si el final del rango cae a menos de 20 líneas del cierre
  de la función o clase que lo contiene, el rango se expande automáticamente
  hasta cerrarla y se añade un pie con los símbolos llamados o importados del
  bloque (AST fresco del propio archivo, no del grafo indexado).
- **Schemas ricos**: los hint-maps de `ToolSpec` se compilan a JSON Schema con
  `float`/`number`, listas tipadas (`list[string]` → array con `items`) y
  uniones de literales como `enum`, además de descripciones por parámetro
  (`param_descriptions`) para las tools críticas.
- **Telemetría viva**: cada tool del loop emite un `ProgressUpdate` de stage
  `tool_loop` que llega en vivo a la CLI, la TUI y la píldora de fase de
  Desktop (`Ejecutando find_references (2/8)...`); la llamada final forzada
  (cuando se agotan las iteraciones) streamea el texto de salida. Los pasos
  intermedios no streamean para evitar fragmentos fantasma.
- **Lean prepass**: cuando el alias habla tools nativas, el contexto
  ensamblado pasa a ser lean — menciones del usuario + un índice compacto de
  rutas candidatas con sus símbolos (`ruta: simbolo:linea kind`) — en lugar de
  los cuerpos crudos de retrieval/pipeline; el presupuesto de entrada queda
  para las observaciones reales del loop.
- **Loop-breaker**: una lectura repetida con argumentos idénticos no se
  re-ejecuta: el arnés responde con una nota de dirección para que el modelo
  cambie de herramienta. Las tools con efectos (tests, escrituras) siempre se
  re-ejecutan y una escritura exitosa invalida la memoria de lecturas: el
  ciclo editar → probar → corregir queda intacto.

### Subagentes con evidencia completa y pizarra del padre

El mini-loop de tools de cada subagente conserva la conversación íntegra: el
informe final JSON razona sobre las observaciones completas (rebalanceadas a un
presupuesto colectivo de 16.000 caracteres repartido entre las tools
ejecutadas), no sobre un resumen truncado, y cada lote de resultados lleva su
antecedente de assistant. Si el `proposed_patch` no materializa porque un
bloque SEARCH no coincide, el subagente recibe una ronda de reparación con las
líneas reales del archivo numeradas antes de descartar su trabajo. Antes de
despachar, cada subagente recibe una pizarra de evidencia del padre (rutas ya
leídas según el ledger y firmas de símbolos del grafo, sin cuerpos) para no
repetir lecturas desde la primera iteración.

### Decisor de misiones con entrega nativa

`JobStepDecider` ya no depende solo de JSON a pulso: cuando el proveedor habla
tools nativas, la decisión llega vía la tool `submit_decision` con schema
restringido (enum de `status` y de `action_type`), y la validación posterior
(estado, acciones, hardening anti-bucle) es la misma para ambos caminos. Un
fallo del camino nativo cae al JSON con reintentos de siempre; el fallback
determinístico queda como última capa.

## Misiones y runtime persistente

Nexo crea un `AgentJob` para cada objetivo durable. Un job tiene estado
(`queued`, `planning`, `awaiting_approval`, `running`, `validating`, `repairing`,
`blocked`, `failed`, `completed`, `cancelled`), prioridad, bandera `autonomous`,
plan serializado, patch pendiente, memoria de trabajo, checkpoints semánticos,
artefactos, rutas afectadas, trazas y resultado final.

El runtime:

- elige el siguiente job por FIFO + prioridad + memoria operativa;
- planifica con `JobPlanner`, ejecuta un paso por tick, guarda el resultado en
  `JobWorkingMemory` y pide la siguiente acción a `JobStepDecider`;
- guarda un `SemanticCheckpoint` tras acciones, evaluaciones y reanudaciones;
- reintenta una salida JSON inválida del modelo antes de bloquear el job;
- bloquea por presupuesto (`llm_token_budget`, 24 000 tokens estimados por
  defecto) con `llm_token_budget_exceeded`;
- pausa en `awaiting_approval` las acciones no autoaprobables (`/approve`,
  `/cancel`);
- en jobs `autonomous=True` solo autoaprueba acciones de bajo riesgo
  (`read_file`, `list_dir`, `search_repo`, `inspect_inventory`, `run_tests` y la
  previsualización de `propose_patch`);
- valida el cierre con `JobObjectiveEvaluator` y `ObjectiveEvaluator` sobre
  evidencia antes de marcar `completed`
  ([validation-profiles.md](validation-profiles.md));
- registra eventos de aprobación, patch, reparación, drift, decisiones y cambios
  de estado.

`POST /tick` en la API HTTP ejecuta un avance acotado: planificar, ejecutar una
acción, observar, decidir o evaluar el cierre, sin bucles infinitos dentro de un
mismo tick. En modo daemon (`--daemon`) el tick corre en segundo plano; las
mutaciones del runtime se serializan con un `RLock` (`AgentRuntime._mutation_lock`)
cuando conviven el hilo del daemon y el del servidor HTTP.

### MissionMode

| Modo | Orientación |
|---|---|
| `EXPLORE` | leer, buscar y explicar |
| `PLAN` | estrategia, riesgos, criterios y próximos pasos |
| `BUILD` | cambios seguros con política de riesgo, checkpoints y validación |
| `REVIEW` | arquitectura, calidad, deuda y riesgos |
| `DEBUG` | diagnóstico de errores; puede proponer o aplicar un fix según permisos |
| `AUTONOMOUS` | misión completa con contexto, plan, acciones, validación, reparación y reporte |

`EXPLORE`, `PLAN` y `REVIEW` son modos de solo lectura: bloquean acciones con
efectos (`mission_mode_read_only`) y exigen cambiar a `BUILD`, `DEBUG` o
`AUTONOMOUS` para ejecutarlas; todo sigue sujeto a permisos y aprobaciones.
Secuencias típicas: revisión `EXPLORE → REVIEW`; plan `EXPLORE → PLAN`;
depuración con patch `EXPLORE → DEBUG → PLAN → BUILD`; corrección autónoma
igual, con fases internas `VALIDATE`, `REPAIR` y `REPORT`.

Cada job mantiene un `MissionTodo` persistido; `/status`, el dashboard, los
reportes y los jobs restaurados muestran progreso, evidencia, riesgos y enlaces a
checkpoints.

### Conflictos entre misiones

Cuando dos misiones quieren tocar lo mismo, la estrategia por defecto es segura
(`plan_without_write`). `wait` deja la misión como `waiting_for_lock`;
`cancel_blocked` cancela la misión bloqueada sin tocar a los dueños del lock;
`merge_plan` prepara un plan de reconciliación con aprobaciones y nunca aplica
cambios solo; `retry_after_release` vuelve a pedir el lock solo si ya está libre.

### Worktrees gobernados

`/worktrees create <branch> [base_ref]` prepara `git worktree add -b ...` bajo
`<repo>.worktrees/`, y `/worktrees remove` prepara la limpieza sin `--force`.
Ambas quedan como acción pendiente `SHELL_GIT_WRITE` con confirmación estricta
`git worktree`. Una misión puede ejecutarse dentro de un worktree con
`/mission new ... --worktree <name>` o `worktree_name` por HTTP; el runtime
reconstruye la ruta y bloquea rutas externas o inexistentes. `/mission cleanup <id>`
prepara la eliminación del worktree de una misión terminada.

## Recuperación de contexto

La indexación local guarda por archivo: ruta, tamaño y fecha; puntuación de
relevancia de 0.0 a 1.0; importancia (`critical`, `important`, `supporting`,
`accessory`); tipo y categoría estructural; dependencias; palabras clave; resumen
breve; y referencias a fragmentos por función, clase o sección.

- El código no se guarda en `index.json`: vive en archivos separados en `chunks/`.
- El inventario respeta el `.gitignore` del proyecto (con `pathspec`, o un
  fallback simple si no está).
- Los embeddings (`sentence-transformers`, extra `[semantic]`) son opcionales; sin
  ellos se usa `HashEmbeddingBackend` offline.
- El **grafo de código** es un índice derivado de `inventory.py` y `chunker.py`:
  acelera la recuperación, calcula el impacto antes de un patch y alimenta
  GraphRAG (opt-in). No es fuente de verdad ni bloquea el arranque; si falta o
  falla, Nexo vuelve al BFS normal. Benchmark en
  [graphrag-benchmark.md](graphrag-benchmark.md).
- El grafo indexa **Python** (módulo `ast`) y, con el extra `[graph-ts]`
  (`tree-sitter`), también **TypeScript/JavaScript** (`.ts/.tsx/.js/.jsx`):
  símbolos, imports/re-exports (con alias de `tsconfig`), llamadas y JSX,
  herencia y tests (`*.test.*`/`*.spec.*`). Sin el extra indexa solo Python,
  exactamente como antes (`NEXO_GRAPH_TS_ENABLED=0` también lo apaga). Los
  contratos espejo entre lenguajes (p. ej. `desktop/src/shared/protocol.ts`
  cita `nexo/bridge/protocol.py` en un comentario) se enlazan con una arista de
  confianza baja, de modo que `impact_surface` de un `.py` alcanza a sus espejos
  TypeScript; las métricas de "importadores" siguen siendo del mismo lenguaje.
- **Navegación respaldada por el grafo** (sin servidor LSP ni subprocess): las
  herramientas de solo lectura `goto_definition`, `find_references`,
  `workspace_symbols` y `document_symbols` (y los mismos métodos de `LspManager`)
  responden desde el grafo, con `confidence` por resultado. Las referencias salen
  de llamadas, herencia e importadores (no son una búsqueda textual exhaustiva);
  `hover` sigue sin estar disponible. Posiciones `line`/`column` en base 1.

## Instrucciones de proyecto

`NEXO.md` es la fuente principal de reglas humanas versionables (`nexo init` crea
una base). Prioridad de carga:

`NEXO.md > AGENTS.md > CLAUDE.md > CODEX.md > README.md`

Nexo carga la primera que encuentra, registra el motivo y no duplica las
secundarias. `operational_memory.json` (aprendizaje local no versionado) y
`system_card.md` (salud observada del agente) son conceptos aparte.

## Memoria y ciclo Dream

`/compact [foco]` resume el historial y el resumen previo con `local_fast` en
cuatro secciones: objetivo, archivos, decisiones y errores. Conserva intactos
los cuatro mensajes anteriores al comando (incluidas sus referencias a adjuntos);
el comando y su nota se registran en el transcript visible sin desplazar esa cola.
El resumen y la cola se guardan para la siguiente sesión. Las llamadas directas a
`ConversationMemory.compact()` conservan el contrato de vaciado, salvo que se pase
`keep_recent`. Si el compactador manual falla, no reemplaza la memoria.

La preparación inicial de cada turno intenta compactar automáticamente si el
prompt supera el 82 % del presupuesto de entrada y hay al menos ocho mensajes.
Emite progreso `compact`, conserva los cuatro más recientes y reconstruye el
prompt y sus presupuestos antes del rebaseline a cloud. Se intenta una sola vez
por turno: las preparaciones de fallback no compactan. Si falla el modelo o su
formato, usa el resumen previo y extractos deterministas; la cancelación se propaga.
El trim sin LLM conserva anclas de rutas, símbolos y errores además del extracto
de 220 caracteres: hasta 12 anclas y 300 caracteres por extracción, con secretos
redactados. El resumen final sigue limitado por `summary_max_chars` (2500 por defecto).
El siguiente prompt usa ese presupuesto completo para el resumen, sujeto al
presupuesto global de entrada; no lo reduce de antemano a su cola de 1200 caracteres.

Ambos compactadores añaden evidencia redactada del registro a la sección de
archivos, con prioridad al ajustar el tamaño: hasta 20 rutas de los últimos 200
registros exitosos de `turn_tool_loop`, `turn_prepass`, `response_cycle` o
`agent_runtime`, y las rutas de los últimos diez patch records. No se duplican
rutas ya listadas; el presupuesto puede recortar detalles. El ledger es global
al perfil y no tiene `conversation_id`: esas rutas son evidencia reciente del
perfil, no una atribución exclusiva a esta conversación.

Nexo reflexiona cada pocos turnos y consolida memoria en un ciclo interno llamado
Dream. Dream no es un comando, pero `/dream-status` muestra su estado. Consolida
patrones de `memory.jsonl`, `reflections.jsonl` y `workflow_trace.jsonl` en
`dream_state.md`; `system_card.md` resume el comportamiento operativo, la tasa de
rollback/revisión y el uso de fallback.

## Persistencia y trazabilidad

Por proyecto, bajo `.nexo_data/<project-id>/`:

| Archivo o carpeta | Contenido |
|---|---|
| `state.json` | historial, resumen, modo y último estado agéntico del turno |
| `index.json`, `chunks/`, `summaries/` | índice estructural, fragmentos y resúmenes jerárquicos |
| `memory.jsonl`, `reflections.jsonl` | journal de conversación y reflexiones |
| `dream_state.md`, `system_card.md` | consolidación de memoria y salud del agente |
| `artifacts/workflow_trace.jsonl` | traza `router → retrieve → dream → reflect → call_model` y trazas agénticas |
| `jobs/<job_id>.json`, `missions/<mission_id>.json` | jobs y misiones persistentes |
| `events.jsonl`, `jobs/events.jsonl` | eventos persistentes |
| `operational_memory.json` | fallos recurrentes, reparaciones y preferencias |
| `reports/` | reportes de misión (`report.md`, `report.json`, `safe_diff.patch`, `timeline.jsonl`) |
| `activity.log` | registro de actividad |

Las conversaciones, adjuntos y el scratch de cada conversación viven en la raíz de
datos nativa (ver [configuration.md](configuration.md#dónde-guarda-nexo-sus-datos)).

Las salidas de acciones, respuestas crudas del modelo y vistas de observabilidad
pasan por redacción local de claves (`api_key`, `token`, `secret`, `password`,
`authorization`) y de tokens largos de alta entropía antes de guardarse o
mostrarse.

## Mapa del código

Resumen por subsistema del paquete `nexo/` (no exhaustivo):

```text
main.py                       lanzador heredado (`from main import main`)
nexo/
  cli.py                      CLI `nexo` y subcomandos
  core.py · engine_services.py · engine_creation.py · app_factory.py
                              motor (contenedor de servicios + fachada)
  turn_coordinator.py · core_turns.py · turn_*.py
                              orquestación del turno
  intent_classifier.py · router.py · strategy.py · pipeline*.py · planner.py
  response_cycle*.py · prompting.py · prompt_profiles.py · prompt_cache.py
                              ciclo de respuesta y prompting
  agent_runtime.py · agent_loop.py · agent_actions.py · agent_action_*.py
  action_bridge.py · action_contracts.py · jobs.py · job_*.py · mission_*.py
  objective_evaluator.py · subagents.py
  runtime/                    ciclo de vida, ejecución, scheduler, aprobaciones, reportes
                              runtime de misiones y jobs
  model_caller.py · model_selection.py · model_config_manager.py · model_inventory.py
  llm_providers/              ollama, llama.cpp, OpenAI-compatible, Anthropic
                              modelos e inferencia
  inventory.py · retrieval.py · embeddings.py · chunker.py · code_graph.py · graphrag.py
  code_graph_ts.py · graph_navigation.py
                              recuperación de contexto (grafo TS/JS y navegación)
  conversation_*.py · filesystem_scope.py · live_file_search.py · file_extraction.py
  attachment_*.py             conversaciones, carpetas de trabajo y adjuntos
  permission_policy.py · risk_policy.py · safety_monitor.py · shell_runner.py
  execution_isolation.py · redaction.py · credentials.py · approval_grants.py
                              seguridad y aprobaciones
  commands/ · command_catalog.py · plugin_*.py
                              comandos públicos y plugins
  http_server.py · http_routes_*.py · http_handlers/ · console_web.py · dashboard.py
                              API HTTP local, Console y dashboard
  bridge/                     sidecar NDJSON del Desktop
  mcp_server.py · mcp_adapter.py · editor_integrations.py
                              MCP y editores
  terminal_face*.py · terminal/
                              cara de terminal
  skills/ · extras/           Skills declarativas y extras opcionales
  licensing.py · license_usage.py · updater.py · beta_readiness.py · doctor.py
                              licencia, actualizaciones, product-check y doctor
  learning*.py · operational_memory.py · dream_scheduler.py · meta_reflector.py
                              aprendizaje y memoria
  validator.py · patcher.py · post_patch.py · patch_*.py
                              validación, patches y rollback
  surgical_edits.py           bloques SEARCH/REPLACE: parser y matcher tolerante; el patcher los
                              materializa a contenido completo antes de crear el PendingPatch
  prompt_cache.py · compaction.py
                              prompt estático + fronteras del prefijo cacheable, y /compact
  defaults/                   models.yaml y risk_policy por defecto empaquetados
desktop/                      app Electron (ver desktop/README.md)
integrations/                 contratos de VS Code y MCP para editores
extras/                       material histórico de extras
tests/ · scripts/ · benchmarks/ · pruebas-nexo/
                              suite, gate, benchmarks y banco de pruebas
```

La deuda estructural conocida y los hotspots que no deben crecer sin justificación
están en [contracts/architecture-baseline.md](contracts/architecture-baseline.md).


El turno y los subagentes comparten también un [transporte por texto JSON](text-tools.md), convertido a los mismos ToolCall antes de ejecutar el registro.
