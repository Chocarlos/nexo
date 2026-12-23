# Contrato de adjuntos conversacionales

🌐 **Español** · [English](conversation-attachments.en.md)

Estado: implementado. Fuente de verdad en codigo: `nexo/conversation_attachments.py`.

## Modelo

`AttachmentRef` es una referencia estricta al almacenamiento privado de una conversacion. No sustituye a `ContextItem`: el turno resuelve los IDs a `ContextItem` y los agrupa en el `ContextBundle` existente.

Campos persistidos: `attachment_id`, `conversation_id`, `display_name`, `mime_type`, `size_bytes`, `sha256`, `source` (`picker|drop|clipboard`), `extraction_status` y `created_at`. No se persisten ruta original, ruta privada, bytes ni preview extraido en la ref.

Layout privado:

```text
<conversation_dir>/attachments/
  refs.json
  blobs/<sha256>
  partials/
  thumbnails/<attachment_id>.png
```

`ContextItemStore` sigue reservado a contexto redactado; nunca almacena los blobs binarios de este contrato.

## API para el bridge (transporte)

El bridge inyecta un `AttachmentStoreFactory` cuya llamada exacta es
`store_factory(conversation_id)`. El factory es quien resuelve el scope ya
autorizado; el store de adjuntos nunca acepta un root enviado por el renderer.
Un evento `attachment.stage` trae una sola operacion con `items[]`, cada item con
exactamente `source_path` y `source` (`picker|drop|clipboard`):

```python
store = store_factory(conversation_id)
items = tuple(
    AttachmentStageItem(
        source_path=item["source_path"],
        source=AttachmentSource(item["source"]),
    )
    for item in request["items"]
)
result = store.stage_many(
    items,
    operation_id=request["operation_id"],
    progress_callback=on_progress,
    cancellation=cancel_event,
)

response = engine.process(
    user_text,
    attachment_ids=tuple(ref.attachment_id for ref in result.refs),
)
```

`stage_many()` usa un unico `threading.Event` de cancelacion y una unica
transaccion de manifest. `operation_id` es obligatorio, se valida y reaparece
en `AttachmentStageBatchResult` y cada `AttachmentStageProgress`.
Su gramatica exacta es `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`: admite `:` para
correlacion del bridge y tiene una longitud maxima de 128 caracteres.
`item_index` es zero-based, `item_count` es el total,
`bytes_copied/total_bytes` describen el item y `batch_bytes_copied` acumula la
operacion. El resultado separa `created_refs` de `preexisting_refs` y conserva
el orden de input en `refs`. Ante fallo/cancelacion se eliminan todas las
refs/blobs nuevas de esa operacion, pero nunca un blob/ref deduplicado que ya
existia antes del batch. Un retry puede reutilizar el mismo `operation_id`.

`stage()` es el wrapper compatible de un solo item. Ambos resuelven el origen
canonico, verifican archivo regular antes y despues de `os.open`, copian por
chunks a un temporal privado `0600`, calculan SHA-256 durante la copia, hacen
`fsync`, publican con `os.replace` y escriben el indice atomico una sola vez.
Cancelacion, ENOSPC o cualquier fallo intermedio limpian el parcial y no crean
una ref fantasma. No hay limite de tamano de staging.

La deduplicacion es content-addressed dentro de la conversacion: los mismos bytes devuelven la misma ref/hash y comparten un blob. El lock es compartido por root entre instancias del store.

Para lifecycle, el adapter debe construir el store sin semantica get-or-create:

```python
store = ConversationAttachmentStore.for_existing_scope(
    scope_store,
    conversation_id,
)
# o, si el root ya fue resuelto por un componente backend confiable:
store = ConversationAttachmentStore.for_existing_conversation(
    conversation_root,
    conversation_id,
)
```

Ambas firmas son estrictas: si la conversacion falta, es link/reparse o
desaparece entre resolve y la creacion del sublayout, fallan sin recrear el
root. `delete()` y `cleanup_conversation()` tambien fallan cerrados si el root
desaparece durante una carrera; nunca usan `parents=True` en ese camino.

Al construir, el store captura la identidad de filesystem del catalogo, root de
conversacion, `attachments/`, `blobs/`, `partials/` y `thumbnails/`. Cada commit
revalida identidad y canonicalidad inmediatamente antes de `os.replace`. Los
writers de refs y miniaturas son `existing-parent-only`: despues de construir
el store ninguna escritura crea parents. Si el catalogo mueve la conversacion a
una cuarentena antes del commit, la operacion falla, el path original no
reaparece y el rollback elimina exclusivamente temporales/blobs creados por esa
operacion usando su file-id capturado. No se presupone ningun lock compartido
con el lifecycle de otro subsistema.

Las eliminaciones tampoco dependen de pathnames autorizados antes del handoff.
`delete`, `cleanup_partials` y `cleanup_conversation` capturan cada archivo
regular con su file-id, revalidan el layout antes/despues y solo borran esa
identidad en el path original. Nunca persiguen datos preexistentes hasta una
cuarentena ni pueden borrar archivos homonimos de un owner nuevo. El syscall
destructivo queda ligado al file handle verificado mediante
`SetFileInformationByHandle` en Windows. Un `dir_fd` POSIX fija el parent pero
no la entrada y, por tanto, no cierra un swap entre `stat` y `unlink`. Como
POSIX portable no ofrece unlink por identidad: stage, cambios de estado y
miniaturas siguen operativos mediante commits anclados a `dir_fd`, pero delete
y cleanup fallan cerrado si existe un artefacto fisico que no puede retirarse.
Un fallo previo al commit puede dejar un huerfano privado para un janitor
especifico de plataforma; nunca se arriesga borrar un replacement por nombre.

### Capacidad backend para open/reveal

El adapter nativo no usa `_blob_path` ni recibe una ruta desde el renderer. Su
port estrecho es `AttachmentMaterializationPort`:

```python
store.invoke_authorized_opener(
    stream_consumer,  # Callable[[BinaryIO], None], inyectado por el backend
    attachment_id=attachment_id,
    conversation_id=conversation_id,
)
```

La implementacion valida ownership e ID, confirma que el layout sigue dentro
del root privado, rechaza symlink/reparse/hardlink, compara identidad
`lstat/fstat`, tamano y SHA-256, y mantiene un lease durante el consumer. El
callback recibe el descriptor ya verificado, no una ruta reabrible, se ejecuta
dentro del backend y no devuelve payload; ningun `Path` o `file://` forma parte
del evento/respuesta IPC.

Esta costura permite consumidores sincronicos de bytes, pero no autoriza por si
sola `open/reveal` del shell. Esas APIs exigen un pathname que el proceso del SO
puede retener o reabrir despues del lease, y su consumo suele ser asincronico:
un temporal con cleanup inmediato tendria una carrera y uno persistente volveria
a exponer una capacidad por nombre. Hasta disponer de un helper nativo basado
en handle/FD con lifetime confirmado, el adapter productivo debe informar
`unavailable` de forma explicita; no debe recuperar `_blob_path` como fallback.

## Entrada del turno e historial

`AttachmentTurnContextBuilder` valida ownership para cada ID antes de crear el
job/model call, extrae desde la copia privada y produce un `ContextBundle`. Los
`ContextItem` resultantes usan `path=""`, `uri=""`, `content_ref=""`. El engine
entrega el `AttachmentTurnContext` tipado al `ResponseCycle` mediante el keyword
`attachment_context`; no convierte el bundle en active-context global. Esa
estructura sigue hasta `ModelCaller.call_model(attachment_context=...)`. La
frontera neutral es `ModelRequest.attachment_context` y la capability
`ModelProvider.supports_attachment_context()` (false por defecto). Antes de
aplicar el presupuesto del prompt, el alias sin capacidad recibe un unico
fallback textual sanitizado mediante `render_attachment_bundle()`; el provider
que declara capacidad recibe el contexto tipado sin ese fallback. Los aliases
alternativos se recomponen y presupuestan con su propia capability.

Un envio sin texto usa de forma efimera:

```text
Analiza los archivos adjuntos y presenta los hallazgos relevantes.
```

El mensaje persistido mantiene `content: ""` y agrega `attachment_refs: [...]`. Mensajes legacy sin esa clave siguen siendo validos. Antes del proveedor, `ConversationMemory.build_messages()` proyecta todo el historial nuevamente a diccionarios `role/content`, por lo que refs y metadata no cruzan el wire antiguo.

### Seam pendiente para reintento tras aprobacion cloud

El subsistema de adjuntos expone `AttachmentTurnContext.to_snapshot()` y
`AttachmentTurnContextSnapshot.from_dict(...).restore(user_input=...)`. El
snapshot tiene schema/version estrictos, conserva IDs, refs, `ContextBundle`
redactado, presupuesto y el bit `attachment_only`; rechaza rutas,
`content_ref`, ownership cruzado, campos inesperados, coerciones/defaults y
secretos sin redactar. La metadata persistible esta limitada a las claves
canonicas de extraccion. Sus valores rechazan `file:` case-insensitive, rutas
drive/UNC/POSIX absolutas, los tokens obvios `%2F`/`%3A`/`%5C`, letras
percent-encoded dentro de `file:` y compatibilidad Unicode NFKC. La decodificacion
anidada se repite hasta estabilizar con un maximo de 32 rondas; exceder ese
presupuesto tambien falla cerrado. Tambien
rechazan caracteres Unicode Cc/Cf (incluidos controles bidi) usados para
ofuscar esas rutas, aun bajo claves neutrales. Valores relativos y HTTP(S)
siguen permitidos. El recorrido recursivo rechaza explicitamente `NaN`, `+Inf`
y `-Inf`; enteros, booleanos y floats finitos conservan sus tipos JSON sin
coercion.

El root debe persistir `attachment_context.to_snapshot().to_dict()` junto al
artefacto `cloud_fallback_approval`. En `/approve` debe cargarlo con
`AttachmentTurnContextSnapshot.from_dict`, restaurarlo usando el input durable
del job, volver a pasarlo como `attachment_context` y exigir que el nuevo
`payload_hash` coincida con el aprobado antes de consumir el grant. Este
contrato no cubre commands/runtime: el retry cloud actual **no se declara
resuelto** hasta que el composition root cablee y pruebe ese flujo end-to-end.

## API para los proveedores multimodales

Los proveedores deben depender del protocolo `AttachmentContentPort`, implementado por `ConversationAttachmentStore`:

```python
ref = port.metadata(attachment_id, conversation_id=conversation_id)
payload = port.read_bytes(
    attachment_id,
    conversation_id=conversation_id,
    max_bytes=provider_cap,
)
for chunk in port.iter_bytes(
    attachment_id,
    conversation_id=conversation_id,
    max_bytes=provider_cap,
):
    ...
```

`DEFAULT_MAX_PROVIDER_BYTES` es 32 MiB, suficiente para un consumidor con cap
PDF de 32 MiB. No existe un techo global adicional: cada consumidor debe pasar
un `max_bytes` entero positivo acorde a su provider, incluso si es mayor. Si el
ref excede ese presupuesto se lanza `AttachmentContentTooLarge` antes de leer;
no hay truncado ni fallo silencioso. Ownership e IDs se validan antes de
derivar la ruta privada y el blob se verifica por tamano y SHA al abrir. El
port no acepta rutas, no devuelve `Path`/`file://` y no permite lectura sin un
limite explicito/default. `open_stream()` es una costura interna para
extractores locales; no forma parte del protocolo de proveedores.

`open_stream`, `read_bytes` e `iter_bytes` comparten la misma apertura
verificada: `lstat`, rechazo de symlink/reparse y `st_nlink != 1`, identidad
pre-open contra `fstat`, tamano, SHA-256 y lease. Un hardlink externo o un
reemplazo entre `lstat` y `open` falla antes de entregar bytes al extractor o al
provider.

El adaptador de integracion con los proveedores queda deliberadamente fuera del
store de adjuntos, pero su mapeo es exacto: `AttachmentDeliveryPort.describe(*,
attachment_id, conversation_id)` llama
`store_factory(conversation_id).metadata(attachment_id,
conversation_id=conversation_id)` y proyecta `sha256/size_bytes/mime_type/
display_name`; `open_stream(*, attachment_id, conversation_id, expected)` vuelve
a resolver metadata, exige igualdad con `expected` y abre
`store.open_stream(attachment_id, conversation_id=conversation_id)`. La capa de
proveedores crea `AttachmentContent` solo para `image/*` y PDF soportados;
texto/Office conserva el `ContextBundle` estructurado o usa un fallback
explicito. Ninguna llamada posicional a `conversation_id` forma parte del
contrato. El provider que realmente convierta a `AttachmentContent` debe
sobreescribir `supports_attachment_context()` a true; el store de adjuntos no
declara por si solo entrega nativa de ningun backend.

## API para el renderer de Desktop (preview/miniatura)

`AttachmentThumbnailService.create/read` recibe siempre `attachment_id + conversation_id`. La salida es PNG sin EXIF, como maximo 512x512 y 512 KiB. El source se rechaza antes de decode si supera 16 millones de pixeles. Traversal, ownership cruzado, IDs invalidos y miniaturas almacenadas oversized fallan cerrados. Si Pillow no esta disponible, la degradacion es explicita; no se fabrica una preview.

## Extraccion local honesta

- Texto/codigo/CSV: lectura acotada y estado `extracted|truncated`.
- PDF: `pypdf` opcional, maximo 64 paginas y presupuesto incremental; cifrado/sin texto degrada a metadata.
- Word/Excel/PowerPoint OOXML: parser ZIP/XML stdlib con limites de miembros, bytes descomprimidos y miembro XML. Se declara fidelidad `basic_ooxml`; no interpreta formulas, graficos, macros ni formato.
- Imagen: dimensiones/metadatos con Pillow opcional; OCR con `pytesseract` opcional y timeout cooperativo. Sin OCR no se infiere contenido visual.
- Formato desconocido o dependencia ausente: `unsupported|metadata_only|failed` con razon explicita.

Todo texto extraido pasa por `redact_context_value` antes del `ContextItem`. Los blobs privados conservan los bytes exactos autorizados; historial, logs, refs y bundles no conservan contenido raw ni ruta original.

## Lifecycle y riesgos residuales

`archive()` es no destructivo. `delete()` elimina ref/blob no compartido/miniatura; `cleanup_conversation()` vacia unicamente el subarbol privado validado, incluidos parciales, solo mientras el root de conversacion siga existiendo.

- Disco: staging no tiene cuota propia y puede agotar el volumen; durante la copia coexistiran origen y temporal. Cancelacion/cleanup limitan el dano, no el consumo maximo.
- OCR/PDF/Office: son parsers locales opcionales sobre entrada no confiable. Los caps reducen disponibilidad/zip-bomb risk, pero una operacion interna de libreria puede no ser interrumpible hasta retornar.
- Concurrencia: `RLock` compartido por root hace linealizables stage/index/delete dentro del proceso. Las lecturas adquieren un lease compartido y liberan el `RLock` antes de entregar el stream/iterador al consumidor; delete/cleanup fallan cerrados mientras exista un lease. Cambios externos del catalogo se detectan por identidad, no por compartir locks. No se promete coordinacion cross-process.
- Open/reveal: el contrato seguro actual es `BinaryIO`, no un path materializado. El adapter debe degradar explicitamente estas acciones hasta disponer de una capacidad nativa con lifetime verificable; nunca debe retornar o reconstruir la ruta privada para el renderer/shell.
- Windows: `0600/0700` es best-effort; la privacidad fuerte depende tambien de las ACL del directorio de datos del perfil.
