# Contrato local: catalogo de conversaciones v2

🌐 **Español** · [English](conversation-catalog.en.md)

Este contrato define el dominio y la persistencia auxiliar consumidos por el
bridge de Desktop. No sustituye `action_contracts.py`, `action_bridge.py`,
`JobStatus` ni la memoria de sesion.

## Construccion

```python
scope_store = ConversationScopeStore(data_root)
catalog = ConversationCatalog(
    scope_store,
    title_generator=local_title_generator,  # opcional; debe declarar local_only=True
    cleanup_hooks=(attachment_cleanup,),    # opcional; hooks locales e idempotentes
)
```

`ConversationScopeStore` conserva su API v1. El layout sigue siendo
`<data_root>/conversations/<conversation_id>/`; `scope.json`, `scratch/`,
`runtime/`, historial y adjuntos permanecen juntos. El overlay de sidebar se
guarda atomicamente en `<data_root>/conversation_catalog.json`. Ese overlay no
duplica titulo, proyecto, permisos, effort, modelo ni timestamps: los deriva del
scope para mantener una sola fuente de verdad.

## `ConversationScope` v2

Campos previos conservados: `conversation_id`, `scratch_directory`,
`project_id`, directorios primario/adicionales, `permission_mode`, aceptacion de
advertencia automatica, busquedas activas e `interrupted_job_id`.

Campos nuevos:

- `title: str`, 1..80 caracteres; placeholder `Nueva conversacion`.
- `created_at`, `updated_at`: ISO-8601 UTC con microsegundos y sufijo `Z`.
- `archived_at: str | None`.
- `reasoning_effort: nexo.contracts.ReasoningEffort`; valores exactos
  `none|low|medium|high|xhigh`, default `medium`.
- `model_target_id: str`; `auto` o `<provider>:<model>`. El provider debe existir
  en `nexo.models.ALLOWED_PROVIDERS` y no puede ser `none`. El modelo admite
  tags/namespaces sin espacios, controles, URL ni backslash.
- `schema_version == 2`.

`with_reasoning_effort()` y `with_model_target()` devuelven scopes inmutables.
Las transiciones reales actualizan `updated_at` de forma estrictamente monotona;
un no-op no cambia el timestamp. Los argumentos posicionales del constructor v1
conservan su orden; los campos v2 se agregaron al final. La aceptacion de la
advertencia automatica exige un `bool` exacto y el dominio no permite construir
`automatic` sin una aceptacion previa valida. Los metodos publicos previos siguen
vigentes.

Al leer v1, el store conserva todos los campos existentes y agrega defaults
v2. Como v1 no tenia timestamps, `created_at == updated_at` se deriva del `mtime`
UTC del `scope.json` antes del replace. La reescritura usa el mecanismo atomico
privado existente y la segunda carga es idempotente. v0 conserva su migracion
segura previa y termina directamente en v2. Versiones futuras, schema
incompatible, effort/modelo/timestamps invalidos fallan cerrados.
`schema` y `schema_version` exigen tipos JSON exactos (`str` e `int` no booleano);
no convierten strings, floats ni booleanos en versiones validas.

## `ConversationSummary`

Contrato frozen para el bridge y el renderer de Desktop:

```text
conversation_id, title, project_id, primary_working_directory,
permission_mode, reasoning_effort, model_target_id,
runtime_status, queued_position,
created_at, updated_at, archived_at
```

`runtime_status` usa solo `idle|queued|running|awaiting_approval|failed|interrupted`.
`queued_position` es opcional y solo puede aparecer con `queued`.
`to_dict()` convierte enums y la ruta primaria a JSON.

Proyeccion recomendada desde el runtime existente:

- `queued` -> `queued`.
- `planning|running|validating|repairing` -> `running`.
- `awaiting_approval|awaiting_user_decision` -> `awaiting_approval`.
- `failed|blocked` -> `failed`.
- `completed|cancelled` o sin job -> `idle`.
- un proceso nuevo normaliza overlays `running|queued` persistidos a
  `interrupted`; `awaiting_approval`, `failed`, `interrupted` e `idle` sobreviven.

El bridge calcula la posicion de cola y llama `set_runtime_status`; el catalogo
no inspecciona `AgentRuntime` ni crea otra taxonomia de acciones.

`ConversationCatalogSnapshot(active_conversation_id, conversations)` es el
snapshot frozen y coherente para sidebar. `snapshot().to_dict()` captura activo
y summaries bajo una sola adquisicion del `RLock`; el bridge y el renderer no deben combinar
dos lecturas que puedan observar instantes distintos.

## API publica de `ConversationCatalog`

- `active_conversation_id -> str | None`: restaura el activo persistido; limpia
  referencias inexistentes, archivadas o en borrado.
- `list(include_archived=False) -> tuple[ConversationSummary, ...]`: orden
  determinista por `updated_at` descendente e id como desempate.
- `get(conversation_id) -> ConversationSummary`.
- `snapshot(include_archived=False) -> ConversationCatalogSnapshot`.
- `create(conversation_id=None, *, first_message=None, title=None,
  activate=False)`: defaults `ask/medium/auto/sin proyecto`; la activacion es
  explicita. `title` y `first_message` son mutuamente excluyentes. El titulo
  explicito usa exactamente el saneamiento local de rename y nunca invoca el
  generador; su calculo ocurre fuera del lock y su persistencia participa en la
  misma transaccion/rollback del alta. Sin ambos conserva `Nueva conversacion`.
  Si falla el commit del scope o del overlay, revierte el directorio nuevo.
- `activate(conversation_id)`: rechaza archivadas y cambia la seleccion visible;
  otra conversacion puede continuar `running` en background.
- `rename(conversation_id, title)`: normaliza, acota y persiste el titulo.
- `ensure_title_from_first_message(conversation_id, first_message)`: idempotente;
  genera fuera del lock y solo reemplaza `Nueva conversacion` mediante
  compare-and-swap, sin pisar un rename ni una conversacion recreada.
- `archive(conversation_id)`: rechaza trabajo vivo, fija `archived_at`, limpia el
  activo si corresponde y conserva todo el directorio privado; un retry
  reconcilia el overlay si el scope ya habia quedado archivado.
- `restore(conversation_id)`: limpia `archived_at` sin activar implicitamente y
  reconcilia runtime faltante tras una transaccion parcial.
- `set_runtime_status(conversation_id, status, *, queued_position=None)`: persiste
  el overlay de sidebar y actualiza monotonicamente `updated_at`.
- `delete(conversation_id, *, confirmed=False, expected_updated_at=None)`: ver
  borrado permanente.
- `retry_pending_deletions(conversation_id=None)`: reanuda journals pendientes y
  devuelve ids finalizados.
- `acknowledge_state_recovery(no_active_work=True)`: despues de que el caller
  reconcilie workers, elimina el bloqueo fail-closed creado por catalogo corrupto.
  Esta confirmacion y `delete.confirmed` solo aceptan el booleano exacto `True`;
  valores truthy no otorgan autoridad destructiva.

Las operaciones idempotentes no reordenan la sidebar. Todas serializan el
read-modify-write con un `threading.RLock` compartido por `data_root` entre
instancias del proceso; no usan asyncio.

Todo metodo publico que recibe `conversation_id` lo canonicaliza una sola vez
con `validate_conversation_id` antes de consultar activo, runtime o journals.
Aliases con whitespace nunca crean claves paralelas. El overlay exige las cinco
claves exactas `schema`, `schema_version`, `active_conversation_id`, `runtime` y
`deletions`; campos ausentes, extra, vacios o con tipos JSON ambiguos activan la
recuperacion fail-closed. El marker y los sidecars son la fuente durable de
integridad, por lo que un `acknowledge_state_recovery` realizado por otra
instancia se observa en el siguiente refresh.

## Titulo local

`ConversationTitleService` solo invoca un generador inyectado que declare
`local_only=True`; nunca importa `ModelCaller`, providers, HTTP ni red. Si falta,
falla, devuelve vacio/control o no declara local-only, usa un fallback
determinista desde el primer mensaje. Tanto generador como fallback colapsan
whitespace, acotan a 80 caracteres, redactan secretos y sustituyen rutas
absolutas sensibles, incluidas rutas citadas o con espacios, antes de persistir.
Tambien eliminan caracteres Unicode de categorias `Cc` y `Cf` para impedir
controles invisibles/bidi en titulos generados o renombrados. Texto ordinario que
no tiene forma de ruta se conserva. Un mensaje vacio conserva el placeholder.
El generador nunca se ejecuta bajo el lock del catalogo.

## Archivo y borrado permanente

Archivar es reversible y no ejecuta hooks. El borrado permanente es una
operacion distinta:

1. El caller (el bridge) muestra id/titulo, exige confirmacion reforzada y vuelve
   a leer el summary.
2. Pasa `confirmed=True` y el `expected_updated_at` recien confirmado. Un bool
   solo no basta; un snapshot obsoleto se rechaza.
3. El catalogo rechaza activa y estados `running|queued|awaiting_approval`.
4. Valida root, hijo directo, identidad de filesystem y ausencia de
   symlink/junction/reparse point (incluidos junctions en Python 3.10); luego
   persiste un journal sin rutas absolutas.
5. Mueve atomicamente el directorio a un hijo directo oculto y validado del root,
   `conversations/.<id>.<deletion_id>.deleting`, en el mismo filesystem. No usa
   un subdirectorio de trash reemplazable.
6. Ejecuta hooks por `hook_id` y persiste cada completado; los hooks deben ser
   locales e idempotentes y reciben solo `ConversationDeleteContext`.
7. Tras completar hooks, registra fase `purging` y la identidad de filesystem de
   la cuarentena autoritativa; luego purga y elimina journal/overlay.

Si falla rename, hook, persistencia o purge, lanza
`ConversationDeletionPendingError` y conserva estado reintentable. Una
conversacion en cuarentena no puede listarse ni activarse. No se restauran datos
vivos tras efectos externos parciales; `retry_pending_deletions` continua desde
los hooks ya completados. El catalogo nunca borra una ruta proporcionada por un
hook. Si `rmtree` elimina parcialmente `scope.json` u otros hijos, el retry de
`purging` ya no depende de esos archivos: exige el mismo hijo directo, identidad
persistida y ausencia de reparse points. Una ruta reemplazada falla cerrada; una
cuarentena ya ausente cierra idempotentemente el journal.

El delete inicial mantiene el lock del store desde la primera validacion, pasando
por la persistencia de `intent`, hasta el `os.replace`; no existe una ventana para
actualizar el scope entre journal y rename. Un `intent` que falla mientras el
origen sigue vivo se retira y la conversacion permanece visible para una nueva
confirmacion. Los retries tambien mantienen el lock desde la ultima validacion
hasta el rename. La fase del journal y el filesystem se reconcilian con una
matriz cerrada: `intent` admite el origen o una cuarentena post-rename validada;
`quarantined` nunca admite que reaparezca el origen y `purging` solo admite la
identidad persistida o una cuarentena ya ausente. Antes de hooks/purge se
verifican identidad, scope esperado y ausencia de reparse points en todo el
arbol. Estados ambiguos permanecen pendientes y no ejecutan borrado.

Si el overlay se corrompe, el catalogo preserva un sidecar `.corrupt`, crea un
marker de integridad y permite reconstruir la lista, pero todo delete nuevo
falla cerrado. Solo puede terminarse un journal si cada record ya esta en fase
`quarantined|purging`, el origen esta ausente y su cuarentena real/canonica pasa
las validaciones correspondientes. Un origen vivo en esas fases es conflicto y
nunca se renombra.
Para el resto el caller debe reconciliar workers y llamar explicitamente
`acknowledge_state_recovery(no_active_work=True)`.

## Errores tipados

- `ConversationNotFoundError`: id valido sin scope vivo.
- `ConversationConflictError`: archivada, cambio de activa bloqueado o borrado
  ya pendiente.
- `UnsafeConversationDeleteError`: confirmacion ausente/stale, activa/trabajo
  vivo o ruta/root inseguro.
- `ConversationDeletionPendingError`: journal recuperable pendiente; expone
  `conversation_id` y `deletion_id`.
- `ValueError`: enum, titulo, modelo, timestamp, queue position o hook invalido.
- `TypeError`: consentimiento de warning no booleano.
- `FileExistsError`: colision exacta o case-insensitive al crear.

Los mensajes nuevos visibles son espanoles ASCII y no incluyen rutas privadas.

## Seams de integracion

Bridge:

1. `create(..., title=title_local, activate=False)` + `activate(id)` cuando el bridge
   ya tenga el titulo local; alternativamente usar `first_message`, nunca ambos.
2. Crear/adoptar el engine existente por `conversation_id`; no adaptar el shape
   del scope.
3. Antes del primer `chat`, llamar `ensure_title_from_first_message`; adoptar el
   scope actualizado si el engine mantiene una copia.
4. Proyectar eventos/job states con `set_runtime_status`.
5. Detener el worker antes de archive/delete; para delete aplicar el gate humano
   reforzado, pasar el booleano literal `True` solo despues de validar su token y
   enviar el `updated_at` fresco. El bridge no debe coercionar strings/numeros.
   Esta parada incluye misiones reanudadas y el runtime propietario dentro del
   conductor compartido del proyecto. Aceptar STOP o marcar el conductor cerrado
   no es un ACK: hay que esperar a que termine el ejecutor y su finalizador. Si
   vence el plazo, conservar la sesion y los datos; no cancelar otros propietarios
   ni cerrar su engine. Tambien retirar los ticks futuros antes de purgar una
   conversacion que parecia quieta.

El renderer de Desktop consume `ConversationCatalogSnapshot.to_dict()` (o un
summary aislado) y no debe releer archivos.
El subsistema de adjuntos implementa `ConversationCleanupHook` con `hook_id` estable y `cleanup`
idempotente; no entrega rutas de borrado.

Riesgo residual documentado: los locks y el compare-and-quarantine son
thread-safe dentro del proceso, no un lock cross-process. La identidad,
revalidacion previa/posterior y el root privado reducen TOCTOU, pero un proceso
local hostil con acceso al perfil sigue fuera de la garantia.
