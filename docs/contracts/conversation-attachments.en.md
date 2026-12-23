# Conversation attachments contract

🌐 [Español](conversation-attachments.md) · **English**

Status: implemented. Source of truth in code: `nexo/conversation_attachments.py`.

## Model

`AttachmentRef` is a strict reference to a conversation's private storage. It does not replace `ContextItem`: the turn resolves the IDs into `ContextItem`s and groups them in the existing `ContextBundle`.

Persisted fields: `attachment_id`, `conversation_id`, `display_name`, `mime_type`, `size_bytes`, `sha256`, `source` (`picker|drop|clipboard`), `extraction_status` and `created_at`. The original path, the private path, the bytes and the extracted preview are not persisted in the ref.

Private layout:

```text
<conversation_dir>/attachments/
  refs.json
  blobs/<sha256>
  partials/
  thumbnails/<attachment_id>.png
```

`ContextItemStore` remains reserved for redacted context; it never stores the binary blobs of this contract.

## API for the bridge (transport)

The bridge injects an `AttachmentStoreFactory` whose exact call is
`store_factory(conversation_id)`. The factory is the one that resolves the
already authorized scope; the attachment store never accepts a root sent by the
renderer. An `attachment.stage` event carries a single operation with `items[]`,
each item with exactly `source_path` and `source` (`picker|drop|clipboard`):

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

`stage_many()` uses a single cancellation `threading.Event` and a single manifest
transaction. `operation_id` is mandatory, is validated and reappears in
`AttachmentStageBatchResult` and each `AttachmentStageProgress`. Its exact grammar
is `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`: it allows `:` for the bridge's
correlation and has a maximum length of 128 characters. `item_index` is
zero-based, `item_count` is the total, `bytes_copied/total_bytes` describe the
item and `batch_bytes_copied` accumulates the operation. The result separates
`created_refs` from `preexisting_refs` and keeps the input order in `refs`. On
failure/cancellation every new ref/blob of that operation is removed, but never a
deduplicated blob/ref that already existed before the batch. A retry can reuse the
same `operation_id`.

`stage()` is the compatible single-item wrapper. Both resolve the canonical
source, verify a regular file before and after `os.open`, copy in chunks to a
private `0600` temporary file, compute SHA-256 during the copy, `fsync`, publish
with `os.replace` and write the atomic index only once. Cancellation, ENOSPC or
any intermediate failure clean up the partial file and do not create a ghost ref.
There is no staging size limit.

Deduplication is content-addressed within the conversation: the same bytes return the same ref/hash and share a blob. The lock is shared per root between store instances.

For the lifecycle, the adapter must build the store without get-or-create
semantics:

```python
store = ConversationAttachmentStore.for_existing_scope(
    scope_store,
    conversation_id,
)
# or, if the root was already resolved by a trusted backend component:
store = ConversationAttachmentStore.for_existing_conversation(
    conversation_root,
    conversation_id,
)
```

Both signatures are strict: if the conversation is missing, is a link/reparse
point or disappears between resolve and the creation of the sub-layout, they fail
without recreating the root. `delete()` and `cleanup_conversation()` also fail
closed if the root disappears during a race; they never use `parents=True` on
that path.

On construction, the store captures the file system identity of the catalog, the
conversation root, `attachments/`, `blobs/`, `partials/` and `thumbnails/`. Each
commit revalidates identity and canonicality right before `os.replace`. The refs
and thumbnail writers are `existing-parent-only`: after the store is built no
write creates parents. If the catalog moves the conversation to a quarantine
before the commit, the operation fails, the original path does not reappear and
the rollback removes only the temporaries/blobs created by that operation using
their captured file-id. No lock shared with another subsystem's lifecycle is
assumed.

Deletions do not depend on pathnames authorized before the handoff either.
`delete`, `cleanup_partials` and `cleanup_conversation` capture each regular file
with its file-id, revalidate the layout before/after and only delete that
identity at the original path. They never chase pre-existing data into a
quarantine and cannot delete same-named files of a new owner. The destructive
syscall stays bound to the verified file handle through
`SetFileInformationByHandle` on Windows. A POSIX `dir_fd` pins the parent but not
the entry and therefore does not close a swap between `stat` and `unlink`. Since
portable POSIX offers no unlink by identity: stage, state changes and thumbnails
keep working through commits anchored to `dir_fd`, but delete and cleanup fail
closed if there is a physical artifact that cannot be removed. A failure before
the commit can leave a private orphan for a platform-specific janitor; deleting a
replacement by name is never risked.

### Backend capability for open/reveal

The native adapter does not use `_blob_path` and does not receive a path from the
renderer. Its narrow port is `AttachmentMaterializationPort`:

```python
store.invoke_authorized_opener(
    stream_consumer,  # Callable[[BinaryIO], None], injected by the backend
    attachment_id=attachment_id,
    conversation_id=conversation_id,
)
```

The implementation validates ownership and ID, confirms the layout is still
inside the private root, rejects symlinks/reparse points/hardlinks, compares the
`lstat/fstat` identity, size and SHA-256, and keeps a lease during the consumer.
The callback receives the already verified descriptor, not a reopenable path,
runs inside the backend and returns no payload; no `Path` or `file://` is part of
the IPC event/response.

This seam allows synchronous byte consumers, but it does not by itself authorize
the shell's `open/reveal`. Those APIs need a pathname the OS process can keep or
reopen after the lease, and their consumption is usually asynchronous: a
temporary file with immediate cleanup would race and a persistent one would
expose a capability by name again. Until there is a native helper based on a
handle/FD with a confirmed lifetime, the production adapter must report
`unavailable` explicitly; it must not recover `_blob_path` as a fallback.

## Turn input and history

`AttachmentTurnContextBuilder` validates ownership for every ID before creating
the job/model call, extracts from the private copy and produces a
`ContextBundle`. The resulting `ContextItem`s use `path=""`, `uri=""`,
`content_ref=""`. The engine hands the typed `AttachmentTurnContext` to the
`ResponseCycle` through the `attachment_context` keyword; it does not turn the
bundle into a global active context. That structure travels down to
`ModelCaller.call_model(attachment_context=...)`. The neutral boundary is
`ModelRequest.attachment_context` and the
`ModelProvider.supports_attachment_context()` capability (false by default).
Before applying the prompt budget, the alias without the capability receives a
single sanitized textual fallback through `render_attachment_bundle()`; the
provider that declares the capability receives the typed context without that
fallback. Alternative aliases are recomposed and budgeted with their own
capability.

A send without text uses, ephemerally:

```text
Analiza los archivos adjuntos y presenta los hallazgos relevantes.
```

The persisted message keeps `content: ""` and adds `attachment_refs: [...]`. Legacy messages without that key remain valid. Before the provider, `ConversationMemory.build_messages()` projects the whole history back to `role/content` dictionaries, so refs and metadata do not cross the old wire.

### Pending seam for retry after cloud approval

The attachment subsystem exposes `AttachmentTurnContext.to_snapshot()` and
`AttachmentTurnContextSnapshot.from_dict(...).restore(user_input=...)`. The
snapshot has a strict schema/version, keeps IDs, refs, the redacted
`ContextBundle`, the budget and the `attachment_only` bit; it rejects paths,
`content_ref`, cross ownership, unexpected fields, coercions/defaults and
unredacted secrets. Persistable metadata is limited to the canonical extraction
keys. Their values reject case-insensitive `file:`, absolute drive/UNC/POSIX
paths, the obvious `%2F`/`%3A`/`%5C` tokens, percent-encoded letters inside
`file:` and Unicode NFKC compatibility. Nested decoding is repeated until stable
with a maximum of 32 rounds; exceeding that budget also fails closed. They also
reject Unicode Cc/Cf characters (including bidi controls) used to obfuscate those
paths, even under neutral keys. Relative and HTTP(S) values are still allowed.
The recursive walk explicitly rejects `NaN`, `+Inf` and `-Inf`; integers,
booleans and finite floats keep their JSON types without coercion.

The root must persist `attachment_context.to_snapshot().to_dict()` next to the
`cloud_fallback_approval` artifact. On `/approve` it must load it with
`AttachmentTurnContextSnapshot.from_dict`, restore it with the job's durable
input, pass it again as `attachment_context` and require the new `payload_hash`
to match the approved one before consuming the grant. This contract does not
cover commands/runtime: the current cloud retry **is not declared resolved**
until the composition root wires and tests that flow end to end.

## API for the multimodal providers

Providers must depend on the `AttachmentContentPort` protocol, implemented by `ConversationAttachmentStore`:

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

`DEFAULT_MAX_PROVIDER_BYTES` is 32 MiB, enough for a consumer with a 32 MiB PDF
cap. There is no additional global ceiling: each consumer must pass a positive
integer `max_bytes` that fits its provider, even if it is larger. If the ref
exceeds that budget, `AttachmentContentTooLarge` is raised before reading; there
is no truncation or silent failure. Ownership and IDs are validated before
deriving the private path, and the blob is verified by size and SHA when opened.
The port accepts no paths, returns no `Path`/`file://` and allows no read without
an explicit/default limit. `open_stream()` is an internal seam for local
extractors; it is not part of the provider protocol.

`open_stream`, `read_bytes` and `iter_bytes` share the same verified opening:
`lstat`, rejection of symlinks/reparse points and `st_nlink != 1`, pre-open
identity against `fstat`, size, SHA-256 and a lease. An external hardlink or a
replacement between `lstat` and `open` fails before handing bytes to the
extractor or the provider.

The integration adapter with the providers is deliberately outside the
attachment store, but its mapping is exact: `AttachmentDeliveryPort.describe(*,
attachment_id, conversation_id)` calls
`store_factory(conversation_id).metadata(attachment_id,
conversation_id=conversation_id)` and projects `sha256/size_bytes/mime_type/
display_name`; `open_stream(*, attachment_id, conversation_id, expected)`
resolves the metadata again, requires equality with `expected` and opens
`store.open_stream(attachment_id, conversation_id=conversation_id)`. The provider
layer creates `AttachmentContent` only for supported `image/*` and PDF;
text/Office keep the structured `ContextBundle` or use an explicit fallback. No
positional call with `conversation_id` is part of the contract. The provider that
actually converts to `AttachmentContent` must override
`supports_attachment_context()` to true; the attachment store does not declare
native delivery for any backend by itself.

## API for the Desktop renderer (preview/thumbnail)

`AttachmentThumbnailService.create/read` always receives `attachment_id + conversation_id`. The output is a PNG without EXIF, at most 512x512 and 512 KiB. The source is rejected before decoding if it exceeds 16 million pixels. Traversal, cross ownership, invalid IDs and oversized stored thumbnails fail closed. If Pillow is not available, the degradation is explicit; no preview is fabricated.

## Honest local extraction

- Text/code/CSV: bounded read and `extracted|truncated` status.
- PDF: optional `pypdf`, at most 64 pages and an incremental budget; encrypted/textless files degrade to metadata.
- Word/Excel/PowerPoint OOXML: stdlib ZIP/XML parser with limits on members, uncompressed bytes and XML member. Fidelity is declared as `basic_ooxml`; it does not interpret formulas, charts, macros or formatting.
- Image: dimensions/metadata with optional Pillow; OCR with optional `pytesseract` and a cooperative timeout. Without OCR, visual content is not inferred.
- Unknown format or missing dependency: `unsupported|metadata_only|failed` with an explicit reason.

All extracted text goes through `redact_context_value` before the `ContextItem`. The private blobs keep the exact authorized bytes; history, logs, refs and bundles keep neither raw content nor the original path.

## Lifecycle and residual risks

`archive()` is non-destructive. `delete()` removes the ref/unshared blob/thumbnail; `cleanup_conversation()` only empties the validated private subtree, including partial files, and only while the conversation root still exists.

- Disk: staging has no quota of its own and can fill the volume; during the copy the source and the temporary file coexist. Cancellation/cleanup limit the damage, not the maximum usage.
- OCR/PDF/Office: they are optional local parsers over untrusted input. The caps reduce availability/zip-bomb risk, but an internal library operation may not be interruptible until it returns.
- Concurrency: an `RLock` shared per root makes stage/index/delete linearizable within the process. Reads acquire a shared lease and release the `RLock` before handing the stream/iterator to the consumer; delete/cleanup fail closed while a lease exists. External catalog changes are detected by identity, not by sharing locks. No cross-process coordination is promised.
- Open/reveal: the current safe contract is `BinaryIO`, not a materialized path. The adapter must explicitly degrade these actions until there is a native capability with a verifiable lifetime; it must never return or rebuild the private path for the renderer/shell.
- Windows: `0600/0700` is best-effort; strong privacy also depends on the ACLs of the profile's data folder.
