# Contrato local: `nexo.desktop_bridge` (v0.7.0)

🌐 **Español** · [English](desktop-bridge.en.md)

## Ruta de modelos del turno (turn_routing v1)

Con `features.turn_routing = 1`, los turnos ejecutados de chat/aprobacion publican
`turn.routing` antes de `turn.end` con
`conversation_id` y `turn_id`. Recoge seleccion, enfoque y llamadas de esa
ejecucion, incluidos fallos y cancelacion. No usa el ultimo resultado mutable del
caller. El colector se propaga a workers propios, se acota y se sella al publicar;
un callback tardio no modifica el turno siguiente.

`requested_model_id` es el ModelTarget observado (`unknown` si no se registro),
`effective_model_id` el ultimo intento de modelo (`none` sin llamadas), y
`fallback_chain` los aliases realmente intentados en orden, hasta 64.
`reasons` contiene hasta 8 razones redactadas; no contiene prompts ni payloads.
`effective_mode` es el enfoque observado o el configurado si `mode_observed`
es falso; `pinned_mode` conserva la seleccion fija de respuesta, distinta de
MissionMode. `call_count` mantiene el total y `truncated` avisa del recorte.

`cloud_used` indica un intento de adaptador cloud que no quedo esperando su
aprobacion previa. No prueba recepcion remota: `cloud_status` distingue `none`,
`returned` (adaptador devolvio respuesta), `unconfirmed` (error/cancelacion o aun
en curso; puede haber egreso) y `awaiting_approval` (sin contacto del adaptador).
Si hubo un intento incierto, prevalece sobre los retornos confirmados del turno.
`data_sent` clasifica los datos entregados a esos adaptadores como `prompt_text`,
`conversation_context` y `attachments`; con estado incierto no certifica que el
proveedor los recibiera. No describe healthchecks ni envios de herramientas.

Desktop muestra estos hechos en Capas, distingue incertidumbre y enfoque solo
configurado, y descarta eventos de un turno anterior o de otra conversacion.

## Correccion de extracciones de adjuntos (attachment_extraction_edit v1)

Con `features.attachment_extraction_edit = 1` (solo se anuncia si el puerto real de adjuntos
implementa `correct_extraction`), `attachment.extraction.update`
(`{attachment_id, preview, expected_revision}`) guarda la correccion del usuario como nueva
revision del artefacto cifrado de la conversacion. `preview` tiene como maximo 100000
caracteres y no admite NUL; `expected_revision` es un entero >= 1 (un booleano no vale). La
respuesta es `ack` + `attachment.extraction.result`, que gana el campo opcional `artifact`
(`{phase, depth, extractor, preview, warnings, provenance, degraded_reason, revision,
corrected_at}`) con el preview integro y la revision vigente: el editor parte de ahi. El campo
`text` del resultado sigue siendo el preview acotado para el contexto del modelo.

Garantias: el guardado es comparacion-y-guardado atomico entre procesos; si el artefacto
cambio responde `error` con `code = extraction_update_conflict` y no guarda nada. Los turnos
siguientes consumen la correccion y una regeneracion automatica no la pisa. El adjunto debe
pertenecer a la conversacion (owner), si no `extraction_update_not_found`.

Contenido: el proceso principal de Desktop descarta cualquier evento cuyo texto contenga rutas
locales, secretos sin redactar, esquemas `file:`/`data:`/`javascript:` o URLs con credenciales o
parametros. Para que una correccion guardada nunca quede sin respuesta, el bridge aplica esa
misma regla ANTES de guardar y rechaza con `extraction_update_rejected_<motivo>` (`type`,
`length`, `control`, `secret`, `scheme`, `path`, `url`). Otros codigos: `invalid`,
`unavailable` (el runtime no permite corregir) y `error`. Limite conocido: una correccion no
lleva guardia de generacion; si el artefacto se regenera con la misma revision, la comparacion
de revision no distingue la regeneracion.

## Biblioteca y diagnostico (library_view v1, diagnostics_view v1)

`library.get` responde `library.snapshot` con el DTO `LibraryView`: skills del catalogo real
(digest, estado, herramientas, modos y si estan activadas en el proyecto), extras instalados
y el catalogo de extras con su integridad, plugins con su estado (incluida la cuarentena por
allowlist) y el estado MCP sin arrancar ningun servidor: las herramientas que publicaria
`nexo.mcp_server --enable`, las aprobaciones MCP pendientes y el comando del cliente.
`library.skill.set` (`{skill_id, enabled}`) es la unica mutacion: la misma activacion por
proyecto que `/skills enable|disable`, validada contra el catalogo; responde con el
`library.snapshot` actualizado. Nada de esto ejecuta codigo de plugins ni de extras.

`diagnostics.get` responde `diagnostics.snapshot` (`DiagnosticsView`): version de Nexo y del
protocolo, raiz y carpeta de datos del proyecto, licencia, aislamiento del runner, si la API
local escucha en `127.0.0.1:7654` y la version instalada (`updates.check_available=false`: la
comprobacion y aplicacion de actualizaciones pertenecen al servicio del updater).
`diagnostics.run` (`{check: "doctor" | "product"}`) ejecuta el doctor con el contexto del engine
o el product-check (que escribe sus artefactos en la carpeta de datos, nunca en el proyecto);
emite un `diagnostics.progress` (`DiagnosticsCheck`) por check y termina con
`diagnostics.report` (`DiagnosticsReport`), ambos correlados por `id`.

## Memoria y observabilidad (memory_view v1, observability_view v1)

Ambas son de solo lectura sobre el engine de la conversacion y responden un evento
correlado (`{id, conversation_id, ...}`); no admiten mas campos que `id` y
`conversation_id`.

`memory.get` responde `memory.snapshot` con el DTO `MemoryView`: `operational` (patrones
activos de fallo y reparacion y preferencias de `OperationalMemory`, con confianza y
observaciones), `risk` (riesgo aprendido por modulo del `LearningProfile`, 0..1, 30 como
maximo), `dream` (estado real del planificador de Auto Dream: si toca, ultima ejecucion,
turnos y segundos restantes y motivos) e `index` (archivos y chunks del inventario, fecha
de indexado, truncado y backend de embeddings). Un inventario aun no indexado sale con
`available=false`.

`observability.get` responde `observability.snapshot` con el DTO `ObservabilityView`:
cola de `activity.log` (200 lineas como maximo, de la mas reciente a la mas antigua),
egreso auditado (auditoria persistida de herramientas web y actividad de egreso a
proveedores de este engine; esta ultima vive en memoria y `provider_egress_scope` lo
declara como `session`), locks de workspace sin `lock_token`, historial de los 50 jobs
mas recientes con modelo y tokens estimados, y metricas agregadas de `MetricsCollector`
con uso por modelo. Todo texto va redactado y acotado.

## Revision (review v1)

Con `features.review = 1`, `review.get` (`{id, conversation_id}`, sin mas campos)
responde `review.snapshot` (`{id, conversation_id, review}`) con el DTO
`ReviewSnapshot`, de solo lectura: estado git del proyecto (`ReviewGitSummary`:
rama, rutas staged/unstaged/untracked hasta 50 por grupo y 10 commits recientes),
worktrees git (`ReviewWorktree`, hasta 50; los 20 primeros con recuento de cambios)
enlazados al job que los declara en `artifacts.worktree` con su estado y el
cleanup preparado por el runtime, conflictos de locks entre misiones
(`ReviewConflict`, del `ConflictResolutionManager`) y puntos de restauracion
(`ReviewRestorePoint`): solo los parches observados por esta conversacion, los
unicos que `tool.run restore_patch` acepta; restaurar sigue pidiendo aprobacion
del runtime. Las lecturas git usan el lector endurecido de solo lectura. Sin repo
git, `git_available=false` con `reason` y el resto del snapshot sigue presente. Si la
carpeta de trabajo aun no esta abierta como proyecto, `reason` es el codigo estable
`project_not_open` y no se lee git (el engine opera en su carpeta scratch).
Todo texto va redactado y acotado. Limite: los puntos de restauracion viven en
memoria de la sesion (64 como maximo) y no sobreviven a reiniciar el sidecar.

`review.worktree.remove` (`{id, conversation_id, target, approval_id?, confirmation_token?}`)
es la unica mutacion: borra un worktree gestionado (`<repo>.worktrees/`) que git lista,
que no es el actual y cuya mision duena (si la hay) ya termino; `ReviewWorktree.removable`
anuncia esa condicion. Sin `approval_id` responde `review.worktree.result` con el DTO
`ReviewWorktreeRemoval` en `status=approval_required`: plan recalculado, un grant no
adivinable de un solo uso con TTL ligado a la conversacion y al argv exacto, y el token
`remove <nombre>` que la persona debe escribir. Solo la segunda peticion con ese grant y ese
token ejecuta `git worktree remove` sin `--force` por `SafeShellRunner` (`removed` o
`failed` con `returncode` y `stderr` redactado: git se niega con cambios sin guardar). El
grant vive en memoria: reiniciar el sidecar invalida confirmaciones pendientes.

## Politica cloud por proyecto (project_cloud_policy v1)

Con `features.project_cloud_policy = 1`, `cloud.policy.get` consulta la politica
y `cloud.policy.set` (`{enabled, consent_version, project_id?}`) la guarda en el mismo
almacen privado consumido por el gate de ModelCaller. Ambos responden
`cloud.policy.changed` (`{id, conversation_id, policy}`); `policy` es el DTO
`ProjectCloudPolicy`. `project_id` opcional cerca el proyecto esperado; Desktop
siempre lo envia al guardar. No se admite cambiar permisos u otros campos.
`consent_version` debe ser la version vigente devuelta por la consulta.

El cambio solo se acepta con la sesion idle y un scope autoritativo consistente.
Fallo o `busy` son correlacionados y no anuncian consentimiento guardado. Sin
politica se hereda la configuracion global; deshabilitada u obsoleta bloquea.
Habilitar nunca relaja la configuracion global, licencia ni aprobacion por envio.
La seccion Nube de Ajustes lee la politica real, muestra consentimiento antes de
habilitar, permite bloquear y espera confirmacion. Descarta respuestas de otro
proyecto/conversacion y no transmite contenido a proveedores por consultar.

## Aislamiento de ejecucion (isolation_settings v1)

Con `features.isolation_settings = 1`, `isolation.get` consulta y `isolation.set`
(`{mode?, provider?, image?, memory?, cpus?, pids_limit?, session?, host_on_approval?}`, al menos un campo)
cambia las preferencias de aislamiento del usuario. Ambos responden
`isolation.changed` (`{id, conversation_id, isolation}`); `isolation` es el DTO
`IsolationView`: `preferences` (lo vigente), `status` (el tier que de verdad usa el
runner de este sidecar: `kind`, `provider`, `real`, `can_execute`, `wrapper_ready`,
`reason`, `risk_profile`), `restart_required` y `env_locked`.

`mode` (`untrusted_only` por defecto, `auto`, `strict`), `session` (`oneshot`,
`persistent`) y `host_on_approval` (booleano, falso por defecto: lo que el humano aprueba
a mano corre en su equipo en vez de en el tier) se leen en cada ejecucion y aplican al instante. `provider`, `image` y
los limites (`memory`, `cpus`, `pids_limit`) se resuelven al detectar el tier al
arrancar: cambiarlos devuelve `restart_required = true`. Las preferencias se guardan en
`<data_root>/isolation.json` y se vuelcan al entorno del sidecar al arrancar sin pisar
las variables `NEXO_SANDBOX_*` que ya estuvieran definidas desde fuera (`env_locked`).
Un campo o valor invalido responde `error` correlacionado y no guarda nada. `status` es
informativo: elegir un modo o proveedor no activa un tier que no existe.

## Enfoque de respuesta persistente (response_modes v1)

Con `features.response_modes = 1`, `mode.get` consulta y `mode.set` modifica el
enfoque de una conversacion. `mode.set {control: "pinned", mode}` acepta
`programacion`, `depuracion`, `explicacion` o `revision`, segun el contrato
original. `{control: "auto"}` libera la fijacion y recupera la seleccion del router.
El campo `mode` opcional con control auto se valida y se ignora.

Ambas peticiones responden el evento `mode.changed` con `id`, `conversation_id`
y `mode`. El DTO
`mode` contiene `control`, `pinned_mode` (null en auto) y `effective_mode` (ultimo
enfoque observado, null antes de observar un turno). La configuracion solo se
confirma despues de persistirla; sobrevive al reinicio. El enfoque fijado prevalece
sobre el sugerido por el router, mientras el ultimo enfoque observado se actualiza.
Un turno, una aprobacion o una actualizacion de bindings en curso devuelve `busy`,
sin cambiar el ajuste. Lectura y escritura conservan la identidad de la peticion.

Este enfoque ajusta las respuestas y es independiente de MissionMode, permisos y
egreso. No concede autoridad para ejecutar efectos. Desktop lo ofrece en Ajustes,
General, para la conversacion activa, y solo muestra cambios confirmados por el
backend. Peers sin la feature muestran el estado no disponible.

## Observaciones del turno y modos (features v1)

`chat` admite `mission_mode` opcional: EXPLORE, PLAN, BUILD, REVIEW, DEBUG o
AUTONOMOUS. Su ausencia conserva la clasificacion automatica. La seleccion no
concede permisos: los gates de archivos, comandos y egreso siguen vigentes.
Se negocia `features.mission_mode = 1`; un renderer con un bridge sin esa feature
mantiene Automatico y no envia el campo. El modo efectivo llega en `turn.details`.
`features.mission_mode_limits = 1` garantiza que EXPLORE, PLAN y REVIEW restringen
los efectos del turno y sus jobs derivados: no mutan archivos ni ejecutan comandos,
tests o reparaciones. Lecturas estructuradas, previews y propuestas siguen disponibles.
La restriccion se conserva al reabrir jobs y no se levanta mediante aprobaciones ni
un modo mas permisivo de un hijo. El renderer solo anuncia ese bloqueo cuando el
peer negocia esta feature; peers antiguos conservan los textos de orientacion.
Los planes, patches y comandos pendientes conservan su modo de origen. Para
ejecutar una propuesta de lectura hace falta un nuevo turno que seleccione
BUILD, DEBUG o AUTONOMOUS; confirmar la propuesta por si solo no concede autoridad.
Son limites por ejecucion, independientes de permisos y acciones manuales de otras
peticiones. No prometen aislamiento del sistema operativo.

`features.turn_details = 1` habilita `turn.details`: incluye `turn_id`,
`conversation_id` y un DTO TurnDetails (modo, contexto usado, riesgo, diff
redactado, archivos aplicados, patch_id, disponibilidad real de snapshot y capas).
Los campos sin observacion son null o listas vacias. Nunca se arrastran datos del
turno anterior. `tool.result` tambien se emite para cada evidencia de herramienta
del worker del turno, con su turn_id y conversation_id, durante el procesamiento.
El bus compartido no permite atribuir eventos de otra conversacion.
`ToolCallDetails` tipa los argumentos saneados y `duration_ms`, medida por el
registro de herramientas; registros antiguos sin medida no muestran un tiempo
inventado. Main conserva solo argumentos admitidos y rutas relativas confinadas.
La tarjeta de aprobacion muestra `risk_level` low/medium/high y la clase/motivo
del servidor cuando existen. El anillo muestra entrada estimada sobre el
presupuesto de contexto del ciclo; sin numerador o limite observados se oculta.

La restauracion usa `tool.run` con `name = restore_patch` y `args.patch_id`.
`args.path` selecciona un archivo del snapshot y `args.hunk_index` un bloque
del diff actual de ese archivo (indice desde cero). Nunca se acepta contenido
de restauracion enviado por el renderer. El servidor reconstruye el bloque,
conserva el resto de efectos y actualiza `turn.details` y los hashes del record
tras cada restore parcial. Las selecciones forman parte del digest del gate.
El bridge solo admite snapshots observados por esa conversacion. El renderer
confirma la operacion y presenta el gate runtime (approval_id y operation/turn_id
emitidos por el servidor); los tokens estrictos se teclean, nunca se inventan.
Cancelar revoca el gate mediante `cancel`. Se verifican hashes actuales y locks
antes de modificar el disco: ediciones posteriores bloquean restore.
Un restore rechazado devuelve en `blocked_reason` un codigo estable, nunca una
frase: por bloque `hunk_redacted`, `hunk_truncated`, `hunk_fingerprint_mismatch`,
`hunk_unavailable` o `hunk_index_invalid`; el renderer lo traduce (es/en).

Cada capa de `turn.details` puede llevar `code` opcional (`plan`,
`instructions`, `applied`, `used`, `tool_results`) y `count`. El renderer traduce
por `code`; `summary` sigue siendo obligatorio y es el respaldo para un sidecar
sin `code` o con un `code` que el renderer no conoce (se descarta, no invalida
el evento). Son campos aditivos dentro de `turn_details: 1`.

Desktop conserva hasta 64 snapshots en RAM (16 Mi caracteres) para la sesion;
no activa persistencia de contenido. `NEXO_PATCH_SNAPSHOTS=1` mantiene la
persistencia local opt-in existente. Sin snapshot disponible no se ofrece
restauracion. Los snapshots y el contenido del contexto nunca salen del proceso
como telemetria; el diff mostrado se redacta.

Sidecar stdio NDJSON que conecta Nexo Desktop con engines independientes por
conversacion. `nexo/bridge/protocol.py` es la fuente de verdad; el espejo
TypeScript vive en `desktop/src/shared/protocol.ts`. El drift test exige 0.7.0
(`PROTOCOL_VERSION`), con conjuntos y shapes exactos; los enums compartidos
(`mission_modes`, `turn_layer_codes`) salen del contrato JSON generado.

## Contrato JSON generado

`docs/contracts/desktop-bridge.contract.json` es la version maquina de este
contrato: identidad y version, tipos de request/evento, enums, limites,
patrones de IDs y la forma de cada mensaje (campos top-level exactos y las
firmas que el contrato fija). Se genera desde Python
(`nexo/bridge/protocol.py` + `nexo/bridge/contract_fields.py`) y no se
edita a mano:

- `python -m nexo.bridge.contract_export --write` lo regenera.
- `python -m nexo.bridge.contract_export --check` falla si el archivo
  commiteado no coincide con un render fresco; pytest exige esa igualdad.

`schema_version` versiona el formato del archivo; `protocol_version` sigue a
`PROTOCOL_VERSION`.

El evento `ready` de protocolo 0.7.0 separa `capabilities.core` (listas exactas
de requests y eventos) de `capabilities.features` (mapa opcional de dominio a
version). El Desktop exige igualdad exacta para `core`, acepta dominios de
feature desconocidos y los expone en el evento `ready` compartido con el
renderer. La forma legacy plana solo se acepta para protocolo 0.5.0; en ese
caso el Desktop normaliza `features` como mapa vacio. Esa compatibilidad con
sidecars 0.5.0 se mantiene mientras el conjunto `core` siga siendo compatible.
El contrato JSON generado registra los campos de `capabilities` y `core` para
detectar drift en Python y Vitest.

El sidecar puede activar el conductor de misiones con
`NEXO_BRIDGE_MISSION_CONDUCTOR=on`. El valor por defecto del sidecar de Desktop
es `off`; la terminal (TUI), que aloja el bridge en proceso, lo enciende por
defecto y la variable `off` lo apaga. Con `on`, `ready.capabilities.features` anuncia `missions: 1` cuando el
worker del proyecto esta activo. El conductor usa un hilo daemon compartido
por proyecto, inspecciona jobs ejecutables y coalesce despertares mientras
avanza mediante `AgentRuntime.tick()`. Al cerrar la ultima conversacion del
proyecto se solicita el cierre y se espera como maximo un segundo; un tick que
ya esta ejecutandose puede terminar despues de ese limite.

El conductor no agrega eventos ni requests; `missions` sigue siendo una capacidad
opcional. La proyeccion visual de misiones es otra feature, `missions_view = 1`.

## Proyeccion de misiones (missions_view v1)

En Desktop una mision es un turno de chat en modo AUTONOMOUS: `MissionController`
persiste un `AgentMission` y delega en un job de turno enlazado por
`artifacts.mission_id`. Durante ese turno el sidecar emite `mission.snapshot`
(`{conversation_id, mission}`, sin `id`) con el DTO `MissionProjection`: objetivo,
estado y fase reales del `AgentMission`, `job_id`, pasos (todos del job), arbol de
ejecucion (run tree del job, aplanado, 200 nodos como maximo), aprobaciones pendientes,
archivos modificados, tests, worktree, resumen y motivo de bloqueo, todo redactado y
acotado. Es el unico escritor de la proyeccion; solo observa saves de la mision y eventos
del hilo del turno, con como mucho una emision cada 250 ms salvo cambios de fase y una
emision final con `active=false` antes de `turn.end`. `approvals_auto` y `cloud_sends` van
`null`: el runtime no los registra por mision y la UI no debe inventarlos.

`mission.get` (`{id, conversation_id}`) responde `mission.snapshot` correlado con la mision
viva del turno en curso o, si no hay turno, la ultima registrada en
`<data>/conversations/<id>/missions.json` (sobrevive a reiniciar el sidecar); `mission: null`
si la conversacion no tiene misiones. Una mision que quedo en una fase de trabajo sin turno
vivo se presenta con `status = "interrupted"` (estado de proyeccion, no del runtime). Detener
una mision activa es cancelar su turno (`cancel` con `turn_id`). No hay pausa.

Con `mission_catalog = 1` (mismo registro de handlers que `missions_view`):
`mission.list` (`{id, conversation_id, offset?, limit?}`, `offset` 0..10000 y `limit` 1..50,
20 por defecto) responde `mission.catalog` con `MissionCatalog`: filas de todas las
conversaciones, incluidas las archivadas, de la mas reciente a la mas antigua, con
`conversation_id`, `conversation_title`, `archived`, `mission_id`, `goal`, `status`,
`updated_at` y `active`, ademas de `next_offset` y `truncated` (mas de 10.000 referencias).
Cada fila se relee del archivo de mision bajo el directorio de datos; el indice privado no
concede autoridad de lectura por si solo, y una mision ilegible se omite. `mission.report.get`
(`{id, conversation_id, mission_id}`) responde `mission.report` con `MissionReport`
(`filename` `nexo-mission-<mission_id>.md`, `content` Markdown redactado de como mucho
48.000 caracteres y `truncated`) solo para misiones de esa conversacion. Es un resumen de la
proyeccion, no el registro completo de ejecucion. Ninguna de las dos lanza, reanuda ni
cancela misiones.

Consumidores: `tests/test_bridge_contract_drift.py` compara contra este JSON el
espejo TS (version, uniones, limites, shapes, firmas y DTOs) sin correr Node, y
`desktop/src/shared/protocol.test.ts` lo importa para comparar
`REQUEST_TYPES`, `EVENT_TYPES`, `PROTOCOL_VERSION` y los limites espejados.

## Invariantes

- `turn.outcome` pertenece a la feature opcional `turn_outcome: 1`, fuera del
  conjunto exacto de eventos `core`. Resume el resultado de producto del turno
  (`ok`, `partial`, `needs_input`, `provider_unavailable`, `validation_blocked` o
  `unsafe`) y sus `recovery_actions`. El parser NDJSON solo entrega el evento
  despues de aceptar un `ready` que anuncia esa feature.

- `approval.list` / `approval.get` pertenecen a la feature opcional
  `approvals: 1`, fuera del conjunto exacto `core`; se anuncia solo si ambos
  handlers estan registrados. Responden `approval.list.result` (`items`) y
  `approval.get.result` (`item` o `null`) por el canal normal, con el
  `conversation_id` del request. Son de SOLO LECTURA (sin aprobar ni resolver):
  agregan jobs persistentes en `awaiting_approval`/`pending_patch`, aprobaciones
  de tools de las sesiones abiertas y aprobaciones MCP pendientes. Cada
  `ApprovalItem` lleva `id` estable (`<fuente>:<sha256>`), `source`, `kind`,
  `summary` redactado, `risk`, `created_at` y `project_id`/`session_id`/`job_id`;
  nunca el payload ni secretos. La lectura corre fuera del hilo lector. Una
  fuente que falla produce un `error` correlacionado, nunca una bandeja parcial.
  Pendiente: egress cloud como fuente propia (hoy visible solo via jobs) y el
  evento `approval.changed`, que no se emite porque no hay un punto fiable unico
  de cambio entre jobs, sesiones y MCP.

- Un solo sidecar, sin red: un objeto JSON UTF-8 por linea.
- `hello` y `shutdown` son globales. Todo otro request, salvo las operaciones
  globales de catalogo/paralelismo, lleva `conversation_id` validado.
- Cada conversacion tiene `BridgeSession`, engine, memoria y suscripcion a
  `EventBus` propios. Todo evento de turno queda sellado con su
  `conversation_id`; cambiar la activa no cancela trabajo.
- Solo existe una operacion de runtime por conversacion. El pool global permite
  1..8 operaciones simultaneas (default 2); el exceso entra FIFO y publica su
  posicion.
- Las aprobaciones se ligan a `conversation_id`, `turn_id`, job/pending y
  fingerprint. Un pending obsoleto o cruzado falla antes de llamar al engine.
- `WorkspaceLockManager` y el patcher siguen siendo la autoridad de conflictos.
  Engines del mismo workspace canonico reciben el mismo manager.
- Restaurar nunca reejecuta una operacion. Todo `running`/`queued` previo se
  convierte en `interrupted` con `recovery=true`.
- Errores/logs de infraestructura se redactan. `token` y `message` son contenido
  visible del modelo y no se reescriben.

## Autoridad de conversaciones

`ConversationLifecyclePort`/ConversationCatalog es la autoridad productiva de
las conversaciones conocidas y de `active_conversation_id`. Si el catalogo
contiene A/B y marca B activa, un bridge state stale no crea
`desktop-default`, no reemplaza B y no construye ningun engine hasta el primer
request para una conversacion. Solo un catalogo realmente vacio crea y activa
su conversacion inicial.

`conversation.create` llama `create(title=..., activate=True)`: el catalogo
crea atomica y activamente con defaults ask/medium/auto/sin proyecto. El bridge
persiste el mismo ID activo y publica `conversation.changed` seguido de
`conversation.catalog`. Un turno de la conversacion anterior sigue ejecutando.

El primer `chat` textual aceptado llama una sola vez
`ensure_title_from_first_message`; attachment-only no titula. La operacion es
local, por conversacion y corre fuera del reader. Un fallo no invalida el turno.

Cada snapshot del pool se refleja con `set_runtime_status(conversation_id,
runtime_status=..., queued_position=...)`. Por eso `conversation.list` y una
reconexion muestran los mismos `idle|queued|running|awaiting_approval|failed|
interrupted` que los eventos, incluida la renumeracion FIFO. El Summary
retornado se publica como `conversation.changed(change=runtime)` para propagar
su `updated_at`. Si el port falla, el bridge no adelanta su cache: publica un
error acotado y reintenta la misma transicion sin mentir en el catalogo.

Los summaries archivados siguen visibles en `conversation.catalog`, pero no
son routables para chat/settings/adjuntos ni construyen engine. Solo operaciones
de lifecycle validas (restore/rename/delete) pueden referenciarlos. Al iniciar,
un summary que aun declare `running|queued` sin operacion durable se reconcilia
a `interrupted/recovery`, incluso si esta archivado; nunca se reejecuta. Un
`awaiting_approval` se conserva y, al abrir lazy el engine, se reconstruye el
binding y preview server-owned. Si el pending ya no existe, converge a
`interrupted` en vez de inventar un grant.

## Chat

`chat` acepta `text: string` y `attachment_ids: string[]`. El texto puede ser
vacio solo si hay al menos un ID. Los IDs son opacos, maximo 64, sin controles
ni separadores de ruta. Los campos legacy `attachments`, `paths` y
`attachment_paths` se rechazan; una ruta absoluta tampoco puede hacerse pasar
por `attachment_id`. El bridge nunca concatena rutas al prompt.

El port de adjuntos resuelve los IDs dentro del `ConversationScope` y produce
refs/contexto estructurados en `engine.process(..., attachment_ids=...)`. El
bridge no renderiza `ContextBundle`, no muta `session.active_context` y no
duplica texto. `conversation.history` conserva `attachment_refs` opacas y
elimina cualquier ruta/URI antes del wire.

## Requests

Globales:

| `type` | campos | resultado |
|---|---|---|
| `hello` | - | `ready`, `parallelism.changed`, catalogo y recovery |
| `shutdown` | - | `ack` y cierre idempotente |
| `parallelism.set` | `parallelism` | cambia 1..8 sin cancelar activos |
| `conversation.list` | - | `ack` + `conversation.catalog` |
| `conversation.create` | `title?` | crea y activa atomicamente |

Conversacionales:

| `type` | campos principales | efecto |
|---|---|---|
| `chat` | `text`, `attachment_ids?` | turno streaming; attachment-only valido |
| `approve` | `turn_id`, `token?`, `job_id?` | aprueba solo el pending ligado |
| `reject` | `turn_id`, `job_id?` | rechaza solo el pending ligado; job obligatorio cuando el approval lo incluye |
| `cancel` | `turn_id?` | cancela solo la operacion de esa conversacion |
| `status` | - | snapshot redactado del runtime |
| `conversation.get` | - | scope e historial |
| `conversation.activate` | - | cambia la activa sin cancelar |
| `conversation.rename` | `title` | delega al catalogo |
| `conversation.archive` | - | delega al catalogo |
| `conversation.restore` | - | delega al catalogo |
| `conversation.delete` | `confirmation`, `expected_updated_at` | exige exactamente `borrar <conversation_id>`; borra tambien la abierta o la que trabaja (ver abajo) |
| `attachment.stage` | `id`, `operation_id`, `items[]` | staging batch no bloqueante; `id == operation_id` |
| `attachment.cancel` | `id`, `operation_id` | senala el batch exacto; `id == operation_id` |
| `attachment.remove` | `attachment_id` | quita por ID/scoped owner |
| `attachment.thumbnail` | `attachment_id` | miniatura base64 protocol-safe |
| `attachment.open` | `attachment_id` | abre mediante el port, sin devolver ruta |
| `attachment.reveal` | `attachment_id` | revela mediante el port, sin devolver ruta |
| `attachment.extraction` | `attachment_id` | consulta extraccion sin rutas/URI |
| `attachment.extraction.update` | `attachment_id`, `preview`, `expected_revision` | feature `attachment_extraction_edit`: corrige el preview extraido con comparacion de revision |
| `model.list` | - | catalogo `ModelTarget` |
| `model.set` | `model_id` | seleccion por conversacion |
| `effort.set` | `effort` | `none|low|medium|high|xhigh` |
| `commands.list` | - | catalogo `PublicCommandDescriptor` |
| `credentials.list` | - | catalogo seguro de aliases y estado enmascarado |
| `credentials.set` | `credential_name`, `secret` | guarda por el `CredentialStore`; el valor no se devuelve ni entra al chat |
| `credentials.delete` | `credential_name` | elimina solo la entrada guardada (nunca una variable de entorno) |
| `permission.set` | `mode`, `warning_accepted?`, `apply?` | politica central existente |
| `working_directory.add` | `path`, approval fields | herramienta publica existente; grant ligado obligatorio |
| `project.open` | `path`, approval fields | abre proyecto con grant y resincroniza bus/locks |
| `tool.run` | `name`, `args?`, approval fields | herramienta gobernada |
| `search.cancel` | `search_id` | cancela busqueda scoped |

El renderer asigna un `id` antes de enviar `tool.run`; `runTool` devuelve ese
mismo identificador. El `ack` aceptado vincula `id` con el `operation_id`
server-owned, que despues identifica los estados y la cancelacion de esa
operacion. `tool.result`, `busy` y `error` conservan el id de la peticion.
Las consultas de Grafo y Memoria correlacionan por id y conversacion, sin
atribuir respuestas por nombre de herramienta ni tomar el primer ack recibido.
Un timeout o una desconexion no demuestra que una escritura no ocurrio: no
provoca reenvio automatico ni se anuncia como guardada sin resultado confirmado.

`conversation.delete` borra tambien la conversacion abierta y la que esta
trabajando. El motor, en el hilo lector (ningun request nuevo entra a esa
conversacion mientras tanto), cancela el turno en curso o en cola, descarta las
aprobaciones pendientes, cancela las copias de adjuntos y espera como maximo 8 s
a que pare todo. Solo entonces mueve la activa a la conversacion mas reciente de
las demas (o crea una vacia si era la unica), cierra la sesion y llama al
catalogo, que repite sus salvaguardas: no borra la activa ni una que figure
`running|queued|awaiting_approval`. Con trabajo en curso `updated_at` se mueve
por si solo, asi que el `expected_updated_at` del cliente solo se compara con la
conversacion quieta; tras parar el trabajo se relee el vigente y es ese el que
recibe el catalogo. Si algo no para a tiempo no se borra nada, la sesion sigue
abierta y el `error` lleva `code: delete_work_pending` (reintentar cuando pare).
Si el catalogo rechaza el borrado, la activa vuelve a la conversacion original.
El trabajo de segundo plano del conductor de misiones (`NEXO_BRIDGE_MISSION_CONDUCTOR`,
desactivado por defecto) se cancela al cerrar la sesion, como en archivar.

### Grafo de codigo

La feature opcional `code_graph: 1` anuncia `graph.get`, `graph.rebuild`,
`graph.impact`, `graph.subgraph` y `graph.ask` para la conversacion activa.
`graph.get`/`graph.rebuild` entregan `graph.snapshot`; reconstruir emite
`graph.progress` (started/completed). Impacto y exportacion entregan
`graph.impact.result` y `graph.subgraph.result`; la consulta estructural
entrega `graph.answer`. Conservan `id` y `conversation_id`.
El snapshot limita nodos y aristas, marca truncacion y conserva riesgo real.
Las comunidades usan el detector del runtime, con fallback por directorio; la consulta de
rutas/simbolos no llama a un modelo ni habilita egress cloud.
La carpeta abierta explicitamente como proyecto delimita el indice y el grafo,
incluso si es una subcarpeta de otro repositorio Git. No se amplia al ancestro.
`graph.ask` acepta `selected_id` opcional para preguntas sobre el nodo elegido;
una ruta o simbolo explicito en la pregunta tiene prioridad. Responde con
`kind`, `values`, `nodeIds`, `usesModel: false` y `truncated`, ademas de `text`
como fallback. Calcula caminos dirigidos y superficie de impacto real; un nodo
eliminado no se presenta como impacto cero. El renderer localiza los hechos en
es/en y anuncia los recortes. Si `NEXO_GRAPHRAG_ENABLED=1` y hay resúmenes
guardados del proyecto, puede consultarlos para contexto de arquitectura sin
generar resumenes nuevos ni llamar a un proveedor. Se descartan miembros
obsoletos; sin evidencia se pide una ruta o seleccion, sin inventar respuesta.
Las intenciones estructurales distinguen el sentido: `que importa X` o
`dependencias de X` responden `kind: dependencies` (lo que X importa);
`quien depende de X` responde `impact` (dependientes, el impacto de cambiarlo);
`tests de X` responde `tests`; `modulo mas conectado`, sin un nodo nombrado,
responde `hubs`; `camino de A a B` responde `path_found` o `path_missing`.
`values` solo lleva cadenas o enteros bajo claves que son identificadores.
Los ids y rutas del grafo se conservan tal cual: solo se redactan secretos con
forma reconocible (claves de proveedor, JWT, asignaciones `clave=valor`, cadenas
de conexion); la heuristica generica de alta entropia no se aplica a ellos
porque fundia nombres de archivo largos en un mismo id y el renderer rechaza el
grafo entero ante un id repetido. El snapshot ordena los nodos por (modulo
primero, grado descendente, id), de modo que el recorte a 2.000 nodos y 8.000
aristas conserva los mas conectados; el proceso principal aplica esos mismos
topes y no descarta `path` ni las listas de mas de 256 elementos.
Los nodos incluyen `loc` cuando se pudo contar el archivo indexado. `locCeiling`
y `locCeilingSource` solo aparecen si el proyecto declara un diccionario literal
`LOC_CEILINGS` en `scripts/check_architecture.py`; se lee por AST sin ejecutar el
script. Una declaracion dinamica o mutada queda desconocida. Son metadatos del
snapshot (persistidos y actualizados con el grafo), no un resultado del gate de
arquitectura. Un cache anterior sin esos campos sigue siendo valido.
El inspector consulta `graph.impact` por archivo; sus conteos pertenecen al
analisis del runtime y pueden incluir archivos ausentes del snapshot visible.
Las listas del reporte se acotan a 20 elementos y conservan el conteo total.
La exportacion usa `graph.subgraph` (hasta 50 nodos), marca `truncated` si
recorta nodos o aristas y solo incluye aristas cuyos extremos se exportaron.
El Desktop confirma la descarga despues del resultado correlacionado y descarta
respuestas de acciones al cambiar de conversacion o proyecto.
Abrir archivo y Usar como contexto llaman a `tool.run/read_file` con la ruta
relativa del nodo y `workspace_only: true`, sin ampliar los permisos del runtime.
El backend ancla esa lectura a la raiz del inventario y comprueba su pertenencia
antes y despues de extraer. Solo una lectura
confirmada abre el editor; un extracto recortado se muestra como no editable y
no se sustituyen cambios sin guardar. El contexto se anade al borrador como
contenido local delimitado (hasta 16000 caracteres), para revisar antes de
enviarlo. Los borradores se conservan en memoria por conversacion/proyecto y
se eliminan cuando el backend confirma `conversation.deleted`.
Ejecutar tests usa `tool.run/run_tests` con `paths` (1..20 archivos relativos).
El backend valida el origen y construye un argv con el template del runner
detectado; mantiene aprobaciones y bloqueos. Un resultado pendiente de aprobacion
o sin returncode no se anuncia como PASS. `run_full_test_suite` conserva la
ejecucion completa y no acepta esta seleccion.

### Staging batch

`attachment.stage` exige `id` y `operation_id` iguales, con 1..128 caracteres
`[A-Za-z0-9._:-]`. Se rechaza duplicacion activa y se mantiene una ventana
acotada de replay para IDs completados. `items` tiene
1..64 objetos de forma exacta `{ "source_path": <ruta absoluta>, "source":
"picker"|"drop"|"clipboard" }`. El bridge
deduplica por ruta normalizada conservando el primer orden. Las rutas solo
cruzan este port de staging: nunca aparecen en eventos, chat, thumbnail,
extraccion o errores.

Un `operation_id` identifica el lote completo. `attachment.progress` repite
`id`, `operation_id`, `conversation_id` y un objeto acotado con `item_index`
0-based, `item_count`, nombre base redactado, bytes opcionales y estado. El
resultado `attachment.staged` repite los mismos IDs y contiene
`attachments: AttachmentRef[]`. La proyeccion publica es una allowlist:
exactamente `attachment_id`, `conversation_id`, `display_name`, `mime_type`,
`size_bytes`, `sha256`, `source`, `extraction_status` y `created_at`.
Todos son obligatorios; ownership debe coincidir con la conversacion padre, el
nombre ya debe ser basename, size es un entero seguro JS, sha256 son 64 hex y
source pertenece a picker/drop/clipboard. Los aliases `media_type`, `kind`,
`status`, `thumbnail_available`, metadata arbitraria, rutas, URI y secretos no
se serializan. Un ref invalido/mismatched falla cerrado en staging y se omite
del historial. `conversation.history` usa exactamente la misma proyeccion.

El port recibe callback de progreso y `threading.Event`. El lote es atomico:
ante cancelacion/error, el adapter de adjuntos elimina todos los parciales y refs creados
antes de retornar/propagar; el bridge no publica refs completadas parciales.
Cancelacion publica `error` correlacionado con `code=cancelled` y
`runtime.status=interrupted`. Retornar exitosamente del port declara commit: una
cancelacion tardia no oculta refs ya persistidas. El reader nunca ejecuta la
copia.

El adapter recibe ademas `operation_id` como keyword y debe observar exactamente
el mismo valor que request, progress, result y cancel; no genera un ID alterno.

`attachment.thumbnail.result` contiene solo `mime_type`, `data_base64` y
dimensiones opcionales; el binario decodificado tiene limite duro de 256 KiB.
`attachment.opened` y `attachment.revealed` confirman la accion sin ruta.
`attachment.extraction.result` rechaza claves/valores con rutas o `file://`.

### Aprobacion de egress

Un job server-owned con artifact `cloud_fallback_approval` o
`provider_egress_approval` produce `approval.kind` homonimo y siempre liga
`conversation_id`, `turn_id` y `job_id`. El campo `egress` es allowlist, no una
copia del artifact: solo `provider`, `model`, `attempt_id`, `destination`,
`retention`, `delivery` y exactamente una coleccion canonica. Para
`provider_egress` puede ser `attachments[]` o `manifests[]`, con 1..64
elementos. `cloud_fallback` exige solo `attachments[]`, con 0..64 para admitir
egress text-only legitimo. Cada item debe
contener `attachment_id`, `display_name` basename redactado, `size_bytes`,
`media_type`, destino/retencion/entrega y `sha256` hex valido; `request_id` es
opcional pero se valida cuando existe. Campos semanticos con Cc/Cf/bidi,
rutas, URL con userinfo/query/fragment, Bearer/token/api_key/secret o cualquier
valor que cambie bajo redaccion fallan cerrados. `attempt_id` y request IDs
usan validacion de operation/request ID. Cero items, ambas colecciones, un item
invalido o un lote mayor a 64 fallan cerrado: nunca se trunca ni se omite.
`destination` usa validacion separada: exige HTTPS y DNS valido, salvo HTTP
loopback exclusivo para QA. No admite userinfo, query, fragment,
percent-encoding, controles, roots locales/drive-relative, dot-segments ni
doble slash. El pathname solo puede ser vacio, `/`, `/vN/...` o `/api/...`
con segmentos seguros.
En artifacts de egress de proveedores, `conversation_id`, `provider` y `model` son top-level
obligatorios. El owner debe coincidir con el engine y todo item que tambien lo
declare debe coincidir. Provider/model declarados en manifests se verifican
contra el top-level; attachments pueden omitirlos y heredarlos sin agregarlos
al item wire. Cloud exige top-level `destination`, `retention` y `delivery`;
provider egress puede derivarlos solo si todos los items presentes son
homogeneos. Cualquier top/item mismatch se rechaza. `content_digest` hex es el
digest durable autoritativo. Un `sha256` hex adicional debe coincidir; el
sentinel exacto `[REDACTED_TOKEN]` producido por persistencia puede ignorarse,
pero cualquier otro sentinel/valor se rechaza. El wire elimina content_digest,
owner y provider/model por item, y emite exclusivamente `sha256` con 64 hex.
`path`, `file_url`, `file://`, secretos y claves desconocidas nunca cruzan el
wire. `approve`/`reject` mantienen el gate por `job_id`. Para jobs el bridge no
llama `engine.process("/approve")`: delega a `RuntimeApprovalPort`, que relee el
artifact, compara fingerprint y registra/consume el grant sobre el mismo
attempt/snapshot durable. Si el port no esta cableado, falla cerrado. Nunca
reconstruye desde `job.input_query` ni persiste el comando como entrada nueva.
El inicio del `resolve` es el punto de commit: cancelacion anterior impide la
llamada; cancelacion posterior responde `activity.payload.status=too_late` y el
resultado real prevalece, de modo que nunca se publica `cancelled` tras aplicar
el grant.

Las herramientas aprobadas usan la misma regla. `approved` enviado por el
renderer no es una concesion y se rechaza; solo `approval_id`, `turn_id`, digest
de argumentos y `confirmation_token` estricto pueden consumir una vez el grant.

## Eventos

Globales:

- `ready`: contrato, version y capacidades.
- `parallelism.changed`: limite efectivo.
- `conversation.catalog`: resumenes y `active_conversation_id`.
- `log`: diagnostico redactado.

Conversacionales:

- `ack`, `busy`, `error`.
- `conversation.changed`, `conversation.deleted`, `conversation.scope`,
  `conversation.history`.
- `runtime.status`, `queued_position`.
- `turn.start`, `phase`, `draft.reset`, `token`, `message`, `turn.end`.
- `approval` con `conversation_id`, `turn_id`, `job_id?`, kind/policy y datos
  redactados. `kind` incluye `patch|action|plan|cloud_fallback|provider_egress`.
  Una herramienta nativa con efectos (`apply_file_diff`, `write_file`, `move_path`,
  `rename_path`, `delete_path`, `run_command`, `add_working_directory`,
  `open_as_project`) bloqueada por el modo `ask` en un turno `chat` registra su
  llamada como acción del job del turno (`awaiting_approval`, `kind: action`, con
  `files` y `diff` cuando hay preview) y el turno termina con `turn.end.status =
  awaiting_approval`. Se decide con `approve`/`reject` como cualquier job; aprobar
  ejecuta esa llamada una sola vez y solo si siguen coincidiendo la identidad del intento,
  scope, permisos, capacidades, Skills y huellas de contenido (si cambiaron, el job queda
  `blocked` y hace falta pedirla de nuevo). El grant se consume de forma durable antes
  del efecto. Un corte ambiguo invalida el intento: `/resume` no lo reabre; un resultado
  ya persistido se reconcilia sin repetir el efecto. Las llamadas posteriores del lote
  se descartan, sin reanudar al modelo tras decidir. El resultado llega al chat y su
  `turn.outcome` refleja el estado final del job.
- `attachment.progress`, `attachment.staged`, `attachment.removed`,
  `attachment.thumbnail.result`, `attachment.opened`, `attachment.revealed`,
  `attachment.extraction.result`.
- `model.catalog`, `model.changed`, `effort.changed`, `commands.catalog`.
- `credentials.catalog`: aliases, origen, almacenamiento y pistas
  enmascaradas; nunca incluye una clave ni una ruta privada.
- `credential.changed`: confirma que un alias se guardo o elimino. El valor de
  `credentials.set` solo existe durante ese request y no se convierte en texto
  de chat, estado del renderer ni evento.
- `status`, `permission.warning`, `permission.change`, `tool.result`, `activity`.

Los nombres completos son `ready`, `ack`, `busy`, `turn.start`, `phase`,
`draft.reset`, `token`, `approval`, `message`, `turn.end`, `error`, `status`,
`conversation.scope`, `conversation.history`, `conversation.catalog`,
`conversation.changed`, `conversation.deleted`, `runtime.status`,
`queued_position`, `attachment.progress`, `attachment.staged`,
`attachment.removed`, `attachment.thumbnail.result`, `attachment.opened`,
`attachment.revealed`, `attachment.extraction.result`, `model.catalog`,
`model.changed`, `effort.changed`, `commands.catalog`, `credentials.catalog`,
`credential.changed`, `parallelism.changed`,
`permission.warning`, `permission.change`, `tool.result`, `activity` y `log`.

## Persistencia, engines y cierre

`BridgeStatePort` persiste limite, activos/FIFO/recovery y un espejo del ID
activo; el catalogo prevalece para seleccion/known. Al reiniciar, operaciones
previas pasan a `interrupted` y nunca se llama `run_next` ni se construye un
engine. Las factories usan `resume_jobs=False`.

Los hosts de produccion reservan cada conversacion antes de construir su engine,
incluido el bootstrap, con un lease exclusivo no bloqueante del SO en
`conversation-leases/<id>.lock`. Otra instancia recibe un error al intentar
abrir ese engine; al arrancar, el host (la TUI o Desktop) crea otra conversacion si
otra instancia ya tiene la inicial; la TUI mueve solo su puntero propio y Desktop
la activa del catalogo. El lease no vence por reloj y se libera al cerrar el
engine o morir el proceso. Si el cierre espera un worker o conductor, la reserva
permanece hasta su fin real. La recuperacion del catalogo/pool omite trabajo con
lease vivo ajeno; un crash sin propietario si se recupera como `interrupted`.
Las mutaciones de ciclo de vida conservan la reserva hasta terminar la operacion,
incluso despues de cerrar el engine para borrar su scope. El archivo de lease
vive fuera del scope borrable y nunca se reemplaza ni elimina durante su uso.

Los flags CLI legacy `--workspace`/`--working-directory` solo inicializan una
vez la conversacion bootstrap indicada por `--conversation-id`. Engines creados
despues se restauran exclusivamente por su `ConversationScope`; una nueva
conversacion no hereda proyecto/directorio de otra.

EOF y `shutdown` sellan emisiones, senalan cancelacion, preservan recovery,
esperan workers cooperativos, desuscriben `EventBus` y cierran handles. Un
callback capturado antes del unsubscribe tampoco emite porque la sesion se
marca closed primero. Fallos de `Thread.start`, refresh de bindings, callbacks
de persistencia o servicios de cancelacion son fail-soft y no dejan slots del
pool, sesiones ni engines fantasma. Si un worker ignora cancelacion, el timeout
no cierra su engine bajo ejecucion: el release queda diferido hasta que el
worker termina. El timeout es un unico presupuesto global; el cierre del pool
no vuelve a entrar en ports de catalogo/state potencialmente bloqueados. El
ultimo snapshot activo/FIFO ya persistido se interpreta como `interrupted` en
el siguiente arranque.

## Ports de integracion

- Catalogo de conversaciones: `ConversationLifecyclePort` conserva `ConversationSummary` y
  `ConversationScope`, controla active/defaults/titulo/runtime/delete. Delete
  recibe `confirmed=True` solo despues del gate exacto y
  `expected_updated_at` obligatorio.
- Adjuntos: `ConversationAttachmentPort` conserva `AttachmentRef` y
  `ContextBundle`; es autoridad de ownership, copia, rollback, open/reveal,
  miniatura y extraccion. `stage` recibe el batch exacto, callback y Event; debe
  retornar solo despues del commit atomico o limpiar y propagar cancelacion.
- Composition root/runtime: `RuntimeApprovalPort` resuelve job approvals por
  job/fingerprint contra el snapshot durable; es obligatorio para cloud/job.
- Modelos: `ModelSettingsPort` conserva `ModelTarget` y `ReasoningEffort`.
- Catalogo de comandos: `PublicCommandCatalogPort` conserva `PublicCommandDescriptor`.

La frontera NDJSON serializa contratos reales mediante `to_dict()`. El bridge
no declara stores, modelos ni taxonomias espejo de otros subsistemas.

El listado del catalogo de conversaciones usa `include_archived=True` para el sidebar, pero solo
summaries no archivados son candidatos a activa. Tras archive/restore/delete se
reconcilia atomica y persistentemente: se activa otra disponible o se crea una
nueva si todas estan archivadas. `set_runtime_status` retorna el Summary con
`updated_at` nuevo y el bridge emite `conversation.changed(change=runtime)` una
sola vez por transicion, antes del estado wire correspondiente.

Antes de cada turno/herramienta, el callback de sesion vuelve a consultar
`scope_for(conversation_id)`, refresca `engine.conversation_scope` y el resolver
de tools, llama `ModelSettingsPort.sync_engine` para overrides model/effort y
reaplica la autoridad compartida de workspace. Persistir settings sin refrescar
el engine vivo no satisface el port.

Mientras una conversacion ejecuta o espera aprobacion, `model.list`,
`model.set` y `effort.set` responden `busy` y no mutan bindings vivos. Si el
setting ya fue persistido y el refresh posterior falla, el bridge publica el
`*.changed` autoritativo mas `binding_sync_pending`; el pre-turno siguiente
reintenta, evitando presentar como rollback un valor ya guardado.

Archive exitoso retira/cierra la sesion sin tocar adjuntos; delete inactivo
retira/cierra antes de pedir el purge al catalogo. `model.list`, `model.set` y
`effort.set` crean/sincronizan primero el engine de esa conversacion, de modo que
el port nunca consulta inventario global perteneciente a otra.

## Handlers registrados

`BridgeMultiplexer(request_handlers=...)` acepta un mapa `type -> handler`
(`nexo/bridge/handlers`) para que los metodos nuevos vivan en
`nexo/bridge/handlers/*.py` sin crecer `BridgeSession`. El mapa se consulta
una sola vez, justo antes de caer a la sesion: el request ya paso la validacion
de tipo, `conversation_id` y conversacion conocida, y hereda la creacion
diferida de engine. El registro falla cerrado al construir el multiplexor si el
tipo no existe en `REQUEST_TYPES`, es global o ya lo resuelve una rama propia.
Un handler que lanza produce un `error` redactado `<type>: <Excepcion>:
<detalle>` con `id`. El registro por defecto incluye los handlers productivos
de `approval.list` y `approval.get`; su presencia anuncia `features.approvals`.

## Historial de producto paginado (`history_view: 1`)

`conversation.history.get` lee el transcript privado de una conversacion, separado de la memoria acotada usada por el modelo. Recibe `conversation_id`, `id` opcional, `before` opcional y `limit` entre 1 y 50. `conversation.history.page` devuelve `messages` con identidades estables `id`, `role`, `content` y `attachment_refs` estructurales opcionales; ademas incluye `generation`, `total`, `next_before` y `reset`. La primera pagina contiene los mensajes mas recientes en orden cronologico y `reset=true`; las anteriores llevan `reset=false`. El cursor opaco `generation:seq` se invalida al limpiar la conversacion; un cursor obsoleto o de otra conversacion produce error correlado, sin modificar el turno ni las aprobaciones.

Se conservan los ultimos 10.000 mensajes de usuario/asistente en `transcript.sqlite3` dentro del directorio privado de la conversacion. Se capturan antes de recortar el contexto del modelo. Cada pagina mide como maximo 512 KiB serializada (hasta 50 mensajes, menos si el texto exige mas bytes). El texto persistido se redacta y se limita a 8.000 caracteres, con el marcador visible `[contenido truncado]` cuando corresponde. No se almacenan rutas originales ni contenido de adjuntos en las referencias; las refs se validan por conversacion. La migracion inicial importa solo el snapshot legacy de estado validado, nunca reproduce el journal de intercambios. Limpiar borra el transcript y cambia su generacion; el estado anterior no se resucita si el proceso termina antes de guardar el contexto. Borrar una conversacion purga su directorio privado, incluyendo SQLite y archivos auxiliares.

`conversation.get` conserva el evento core `conversation.history` para compatibilidad y agrega la primera `conversation.history.page` cuando existe transcript. Desktop muestra el contador de mensajes y carga paginas anteriores mediante el control «Cargar anteriores» o al subir al comienzo de la lista virtualizada. Un backend sin la feature conserva el historial core; el cliente no le solicita paginas opcionales. Leer el historial no ejecuta herramientas, interpreta instrucciones, aprueba acciones ni cambia estados terminales de misiones.

Los mensajes del asistente pueden incluir `turn_trace` con el identificador del turno, su estado, tiempos en milisegundos, las últimas 16 fases y los últimos 12 resultados de herramientas. Los resultados preservan el nombre, estado, destino y extracto redactado. Cuando se guardan `outcome` y `recovery_actions`, Desktop los usa para ofrecer las acciones de recuperación del turno. Un `patch_id` opcional enlaza al punto de revisión. La TUI y Desktop muestran la traza guardada al reabrir una conversación. Los mensajes antiguos siguen disponibles con su texto y adjuntos.

## Mantenimiento humano (`diagnostics_actions: 1`)

`diagnostics.action` responde `diagnostics.action.result`, correlado por `id` y `conversation_id`.
No modifica el core 0.7. `operation` acepta `license.import`, `license.clear`, `update.list`,
`update.check`, `update.apply`, `update.rollback`. El documento `license` de importacion solo viaja
como entrada privada (maximo 64 KiB); nunca se devuelve, persiste en el renderer ni se incluye en
mensajes de error. La licencia se verifica con `LicenseService`, sin saltar firma o binding.

Las mutaciones requieren dos requests: primero devuelve `approval_required` con grant aleatorio,
TTL y token escrito; el segundo requiere ese `approval_id` y `confirmation_token` exactos. El grant
liga conversacion, scope, secuencia de turno, operacion, argumentos y estado previo. Es de un uso;
rechazo/cancelacion no redime ni modifica. Cambiar scope, turno, licencia previa o paquete invalida
la aprobacion. El backend debe estar idle y serializa comprobacion/efecto bajo sus locks. Reiniciar
el proceso invalida grants pendientes. `license.clear` siempre requiere `CONFIRM-CLEAR-LICENSE`.

El updater es **offline y del runtime**, no autoactualizacion de Electron. `update.list` descubre
pares `<package_id>.zip` + `<package_id>.json` en `<data_dir>/updates`, hasta 30 candidatos validos.
`update.check` verifica hash, version, compatibilidad y firma declarada usando `ReleaseUpdater`;
no consulta red. El resultado distingue `signature_status`, tambien si el archivo es unsigned.
No acepta rutas del renderer; `package_id` es un nombre simple, sin links/reparse points.

Para aplicar/deshacer, el launcher debe configurar `NEXO_MANAGED_RUNTIME_ROOT` a una instalacion
**inactiva y separada**. Debe contener `.nexo-runtime-installation.json` con
`{"schema":"nexo.managed_runtime","product":"nexo-agent","version":"X.Y.Z"}`. No se permite
reemplazar codigo cargado, ejecutable actual, proyecto o datos de usuario, ni rutas enlazadas.
Un marcador `.nexo-runtime-active` impide mutaciones; el launcher es responsable de mantenerlo
mientras ejecuta ese runtime. El ZIP firmado debe incluir el marcador de version nuevo en
`payload/`. Se copia un snapshot inmutable y se repite la verificacion antes de `ReleaseUpdater.apply`.
No se habilita opt-in unsigned desde Desktop. El indice durable existente permite rollback tras
reiniciar el servicio; `version` identifica la actualizacion que se deshace, nunca una ruta.

Sin target gestionado, source y paquetes Electron muestran `managed_runtime_not_configured`,
permiten comprobacion local y rechazan apply/rollback con `unavailable`. Esto **no certifica un
canal de descarga ni una actualizacion Desktop**: requiere distribucion/launcher independiente.

## Gestion de paquetes de Biblioteca (`library_actions: 1`)

`library.action.prepare` y `library.action.commit` responden `library.action.result` (`LibraryActionResult`),
correlado por `id` y `conversation_id`. `action` acepta `install_extra`, `install_skill`, `remove_extra` y
`remove_skill`; el destino es siempre el proyecto abierto de esa conversacion y el motor debe estar libre.
Para instalar, el renderer no envia rutas: pide al proceso principal el dialogo nativo de ZIP y este envia
`prepare` con `archive_path`. El backend copia el ZIP a un snapshot temporal (1 GiB maximo, 20.000 entradas,
sin rutas duplicadas ni enlaces), lee solo `manifest.json` y devuelve la vista previa: id, nombre, version,
SHA-256, tamano, archivos, herramientas declaradas y nivel de confianza (el hash no acredita autoria). Para
retirar se indica `item_id`; solo se retiran Skills del proyecto y extras instalados.

La vista previa trae `status = "approval_required"`, un `approval_id` de un uso con caducidad (5 minutos) y
el `confirmation_token` exacto (`<action> <item_id>`). `commit` exige ese par y `approved`; `approved=false`
consume la aprobacion y responde `cancelled` sin cambios. La aprobacion queda ligada a la sesion, la
conversacion, el proyecto, la accion, el id, la version y el digest; se instala el snapshot revisado, no el
archivo actual, y una retirada se rechaza si el paquete cambio. La instalacion reutiliza `SkillInstaller` y
`ExtraManager` bajo el lock de mutacion del workspace y revierte el destino si el registro falla. Los
errores solo exponen la clase de excepcion: los metadatos del paquete no son de confianza. No se descarga,
importa ni ejecuta codigo del paquete.


## MissionExtras: lecturas de Plan (`mission_extras: 1`)

Los requests conversacionales `mission.subagents.get`, `proc.list` y `patch.list`
son de solo lectura. Todos reciben `id` y `conversation_id`; solo
`mission.subagents.get` admite ademas `mission_id` opcional, que debe pertenecer
al indice o la mision viva de esa conversacion. Sin ese filtro devuelve los
ultimos resultados registrados entre los 100 jobs mas recientes de su runtime.
No publica progreso interno de subagentes que el runtime no haya registrado.

La respuesta correlada es `mission.extras.snapshot` con `extras`:
`kind` (`subagents`, `processes` o `patches`), `available` booleano,
`reason` (codigo o null), `truncated` booleano, `job_id` (string o null) y
`rows` (hasta 24 elementos). `available: true` con `rows: []` significa vacio;
`available: false` significa fuente no disponible, nunca exito inventado.

- Subagentes: `task_id`, `role`, `state`, `summary` y `proposed_patch`.
  Estados: pending/running/completed/blocked/failed/cancelled/unknown.
  Solo se expone la existencia de una propuesta, nunca su contenido ni autoridad.
- Procesos: `id`, `command`, `state`, `exit_code` (entero o null).
  Estados: running/exited/failed/cancelled/unknown. Solo el manager del
  shell_runner de esa conversacion; leer no lo crea. Su historial es efimero.
  `log_tail` opcional contiene hasta 2000 caracteres redactados de la ultima salida.
- Parches: solo ids observados por la sesion actual, no el store global:
  `patch_id`, `applied_at`, `file_count`, `validation`
  (passed/failed/pending/unknown), `rollback_status`
  (none/rolled_back/rollback_failed/unknown). No incluye rutas, hashes ni diffs.

Las cadenas se redactan y se retiran rutas personales absolutas; ids <=128,
roles <=80, resumen/comando <=600 caracteres. Se descartan campos no declarados
en Electron. El core 0.7 y `ANNOUNCED_FEATURES` permanecen iguales: la extension
se anuncia solo cuando estan registrados sus tres handlers. No agrega acciones,
consentimientos, grants ni arranque/parada de procesos.

El informe de Plan reutiliza `mission.report.get`/`mission.report` de
`mission_catalog: 1`: muestra y descarga el Markdown realmente devuelto, que
es un resumen acotado de la proyeccion, sin inventar archivos de reportes.
Plan consulta al abrirse, permite actualizar y refresca los tres snapshots cada
5 segundos sin peticiones solapadas; al cambiar de conversacion o cerrar el
panel cancela esperas y retira los listeners. No se consulta informe en cada tick.

### Salida de procesos (`process_output: 1`)

`proc.subscribe` y `proc.unsubscribe` reciben `id`, `conversation_id` y `stream_id`
(1..64 caracteres ASCII alfanumericos, guion o guion bajo). Responden con
`proc.stream.status` correlado, con `stream_id` y `active`. Hay una suscripcion
por conversacion; una nueva reemplaza la anterior, y un unsubscribe viejo no
puede cancelar una nueva. Se anuncia solo con ambos handlers registrados.
Suscribirse crea el observador del gestor existente, nunca arranca un proceso.

`proc.output` lleva `conversation_id`, `stream_id`, `proc_id`, `sequence`
creciente, `lines`, `dropped`, `state` y `exit_code` (entero o null). Coalesce
por ventanas de 150 ms: hasta 24 procesos, 32 lineas y 4096 caracteres por
proceso/ventana; cada linea hasta 1000 caracteres. Al superar limites se retiene
la salida mas reciente y `dropped` cuenta lineas omitidas o recortadas. No hay
replay: `proc.list` da una cola redactada para procesos ya arrancados.

Plan conserva como maximo 24 procesos y 80 lineas/8000 caracteres por proceso,
indica perdida de salida y muestra el estado terminal real. Correlaciona
conversacion y stream, descarta secuencias repetidas, se vuelve a suscribir al
cambiar scope y cancela al cerrar Plan, cambiar conversacion o desconectarse.
Si falla la conexion conserva la captura con etiqueta explicita. Cerrar una
sesion retira el observador y detiene su hilo si ya no quedan consumidores.

## Gestion de modelos (`model_management: 1`)

`model.action` recibe `operation` (`status`, `connection`, `download`, `benchmark`, `fallback`) y responde con `model.action.result`, correlado por `id` y conversacion. El catalogo no contacta proveedores. Conexion respeta la politica cloud; benchmark usa un prompt fijo local y omite perfiles remotos. Descarga solo mediante la API de Ollama loopback, sin shell ni redirects. Descarga, respaldo y conexion cloud requieren grant de un uso, TTL de cinco minutos y token `models`, ligado a operacion, configuracion y conversacion. Respaldo reutiliza ModelConfigManager y persiste sin habilitar nube.

El evento existente `permission.warning` con `mode: ask` informa de `permission_degraded`: el bridge emite primero `permission.change` hacia ask. El dialogo solo reconoce el aviso; no vuelve a activar Automatico.

## Canal de actualizaciones (`release_channel: 1`)

`release.channel` recibe `operation` (`check`, `prepare_download`, `download`) y responde con `release.channel.result`, correlado por `id` y conversacion. Es aviso mas descarga verificada, nunca autoinstalacion: no lanza el instalador, no toca licencia ni datos, no sondea y no hay red al arrancar. Cada paso de red es una accion explicita del usuario y no existe repositorio por defecto: `repository` (`owner/repo`) lo escribe el usuario.

- `check` (`repository`, `target`, `current_version`, `package_format` opcional `deb` solo en Linux): consulta `releases/latest` y `SHA256SUMS.txt` del mismo release. Devuelve `current` (sin novedad), `available` con `candidate` (`repository`, `version`, `release_url`, `asset_name`, `size`, `sha256`, `target`) o `failed` con `reason`. Una comprobacion nueva sustituye al candidato anterior, tambien si falla. `target` y `current_version` los fija el proceso principal (plataforma, arquitectura y `app.getVersion()`); el renderer no los envia.
- `prepare_download` (`output_dir`): solo lo emite el proceso principal tras un dialogo nativo de carpeta; el renderer nunca envia rutas. Valida que la carpeta sea absoluta, local, existente, sin enlaces, escribible, sin instalador previo y con espacio. Devuelve `approval_required` con `destination`, `approval_id`, `confirmation_token` (`download <version>`) y `expires_at`.
- `download` (`approval_id`, `confirmation_token`, `approved`): redime el grant (un uso, TTL de cinco minutos, ligado a conversacion, repositorio, oferta exacta y carpeta) y descarga el candidato que retiene el host; el renderer jamas aporta URL, nombre ni ruta. Devuelve `downloaded` con `download` (`path`, `sha256`, `size`), `cancelled` si `approved` es falso o `failed`.

El host guarda la oferta en memoria (30 minutos, una por conversacion). La descarga valida la URL del canal GitHub sin seguir redirects fuera de el, acota `Content-Length` y total (1 GiB, 30 minutos), exige el SHA-256 de `SHA256SUMS.txt` (y el de la API de GitHub si lo expone), escribe un temporal en la carpeta y lo publica de forma atomica sin sobrescribir. Un SHA-256 del mismo canal prueba integridad de los bytes, no la identidad del editor: no hay verificacion de firma ni de editor. Fallo en cerrado: `reason` es un codigo estable (`invalid_repository`, `unsupported_target`, `unsupported_format`, `invalid_version`, `repository_not_found`, `rate_limited`, `server_error`, `http_rejected`, `network_unreachable`, `no_stable_release`, `asset_missing`, `checksum_missing`, `checksum_mismatch`, `download_limit`, `release_rejected`, `no_candidate`, `approval_invalid`, `invalid_destination`, `destination_link`, `destination_unwritable`, `destination_exists`, `insufficient_space`, `busy`, `failed`), nunca texto de red ni rutas. Las operaciones corren en un hilo propio, sin ocupar la cola de la conversacion, y no se solapan por conversacion (`busy`). Esta version no emite progreso ni permite cancelar la descarga en curso.

## Acciones de memoria (`memory_actions: 1`)

`memory.action` (`status`, `dream`, `forget`) devuelve `memory.action.result`. Catalogo sin mutacion; Dream fuerza el ciclo local existente y olvidar elimina solo el patron cuyo digest completo se confirmo. Ambos requieren grant de un uso con TTL cinco minutos y token escrito `dream`/`forget`. Un cambio del patron invalida su seleccion; no se acepta borrar por indice ni ruta. La reserva de bindings impide solaparse con turnos. No habilita egreso, delegacion remota ni modelos de vision.

Los checkpoints de Revision se indexan en almacenamiento privado por conversacion y workspace. Despues de reiniciar se vuelven a validar contra PatchRecordStore; restaurar exige un grant nuevo. Las pre-images persistidas siguen opt-in (`NEXO_PATCH_SNAPSHOTS=1`); sin ellas el checkpoint conserva su historial, con restauracion deshabilitada.

El egreso de modelos se registra en `provider_egress.jsonl` (rotado y redactado), incluso sin observador de turno. Guarda proveedor/modelo, origen del endpoint (esquema, host y puerto), proposito, categorias, vencimiento del permiso de un uso cuando aplica y resultado. Excluye prompts, rutas, adjuntos y credenciales. Si el permiso vence durante la escritura del intento, registra el bloqueo antes de entregar datos al adaptador. `provider_egress_scope: persistent` distingue este historial del port de adjuntos en memoria. Un fallo al abrir el journal impide el dispatch cloud.

## Reanudar misiones (`mission_controls: 1`)

`mission.resume` recibe `mission_id` y responde `mission.resume.result` con el job y su estado. Solo admite una mision registrada en la conversacion; resuelve su job en el servidor. Reutiliza `resume_job`, que rechaza estados terminales o pendientes de aprobacion. Un conductor acotado al job continua sus pasos con los mismos gates de riesgo, permisos, presupuesto, locks y licencia; no activa el conductor global ni ejecuta otros jobs. Cerrar la sesion pide cancelacion cooperativa de su continuacion viva. Catalogo y `mission.get` proyectan el job reanudado.

El comando de usuario `/resume <job_id>` deja el job listo para el siguiente tick del runtime. No sustituye `/approve` ni resuelve una decision humana pendiente.

## Plugins locales (`plugin_management: 1`)

Biblioteca reutiliza `library.action.prepare`/`library.action.commit` con `install_plugin`, `remove_plugin`, `enable_plugin`, `disable_plugin`. Solo el dialogo nativo aporta el ZIP; este contiene un modulo Python con MANIFEST literal y, opcionalmente, README/LICENSE. Maximo 2 MiB comprimidos y 512 KiB expandidos. Preview e instalacion no importan codigo. El destino gestionado es privado y distinto de `nexo_plugins/`; instalar deja el plugin desactivado.

Activar o desactivar requiere el grant existente de un uso, TTL y token escrito, ligado al SHA-256 del codigo validado. Al iniciar, PluginLoader revalida manifest, cuarentena, allowlist y digest de consentimiento antes de importar. Cambios del codigo no heredan consentimiento. Python se ejecuta con los permisos del usuario: no hay aislamiento de plugin ni permisos granulares; la UI lo indica antes de confirmar. Activacion, desactivacion y retirada requieren reiniciar para afectar al codigo ya cargado. No hay catalogo remoto ni marketplace.

## Centro de aprobaciones (`approval_controls: 1`)

Bandeja consulta `approval.list` y revalida cada seleccion con `approval.get`. `approval.action` / `approval.action.result` con `operation: open` abre el job concreto en su conversacion sin cambiarlo ni conceder permiso; aprobar/rechazar conserva `turn_id`, `job_id`, fingerprint y token de la solicitud original. La continuacion ejecuta solo el job seleccionado. La cola muestra fuente, proyecto, fecha y riesgo evaluado por el servidor; un riesgo sin evaluacion se indica como tal.

Para solicitudes del broker MCP existente, `open` devuelve `approval_required`: herramienta, clase de riesgo, hash del payload y TTL. Los args privados no se incorporan a la cola. `approve`/`reject` exige `grant_id` y el token escrito, ligado a ese snapshot y a las instancias de conversacion/proyecto. El grant expira en cinco minutos, se consume una vez y no alarga el TTL original del broker. Cerrar la confirmacion no concede permiso. Esto gestiona el broker de Nexo; la configuracion de servidores MCP externos pertenece a su entrega especifica.

`mission.cancel` → `mission.cancel.result` (`mission_controls: 1`): cancela exclusivamente el job vinculado a la misión de la conversación; devuelve `cancelled` o `cancel_requested` si el ejecutor debe reconocer STOP. Los estados terminales no se reabren.

### Revisión completa de paquetes (Biblioteca)

`LibraryActionResult.review` contiene `source` (`local_zip` o `installed`),
`origin`, `destination`, `files` (archivos del destino), `archive_files`,
`state_files` y `permissions`. Incluye todos los permisos declarados de la
skill (tools, tool_scopes, allowed_modes, scope, requires y resources), o el
permiso de Python del plugin. El resultado acepta hasta 512 herramientas de
128 caracteres, 20.000 entradas de archivos y un plan de hasta 256 KiB; los
planes no representables se rechazan completos, sin truncar permisos.

El servidor conserva una serialización inmutable del plan y liga el grant a
esa revisión y a la huella del destino y su registro. El cliente sólo devuelve
`approval_id`, `confirmation_token` escrito y `approved`; nunca reenvía ni
reconstruye la acción. Un cambio del destino, archivos no declarados o registro
invalida el commit y consume el grant. El ZIP original puede cambiar: se
instala exclusivamente la copia verificada durante la preparación. Los
clientes que no reciben `review` no habilitan confirmación. Se conservan los
tipos de request/evento existentes y la estructura superior del contrato JSON.

### Decisión sobre un checkpoint interrumpido

El bridge de la TUI ofrece el checkpoint de la conversación activa tras adquirir
su lease. La oferta usa `runtime.status` con `status: interrupted`, `recovery: true`
y un `operation_id` con prefijo `recovery:checkpoint:choose:` (Reanudar o Descartar)
o `recovery:checkpoint:discard:` (solo Descartar). La UI debe distinguir estos
prefijos de otras señales de recuperación. El `activity` de tipo `recovery`
publica el ID del job en `payload.job_id`.

`recovery.decide` recibe `id`, `conversation_id`, el `operation_id` exacto de la
oferta y `decision` igual a `resume` o `discard`. El ACK acepta la operación.
El resultado se observa mediante `runtime.status`, `conversation.scope` o
`error`. El `activity` de recuperación estable publica el estado del job o
`discarded` en `payload.status`. Al cambiar una ruta identificada por el job o
los permisos o directorios del scope, la oferta anterior queda invalidada. Al cancelar la operación con `cancel`, usar su ID en `turn_id`.
Los checkpoints anteriores sin huella verificable y los huérfanos admiten
descarte. El bridge registra el descarte en disco antes de limpiar el marcador.
El sidecar de Desktop conserva su arranque habitual.
