# Proveedor Anthropic nativo

🌐 **Español** · [English](anthropic-provider.en.md)

Nexo integra Anthropic con `requests`, sin SDK y sin contacto cloud implicito.
El provider solo acepta `https://api.anthropic.com` en produccion; HTTP queda
limitado a loopback para servidores falsos de pruebas. Los redirects estan
deshabilitados.

## Configuracion

```yaml
cloud_fallback:
  provider: anthropic
  model: <model-id-from-v1-models>
  enabled: true
  base_url: https://api.anthropic.com
  api_key_env: ANTHROPIC_API_KEY
```

La credencial se obtiene con `resolve_api_key`. `ANTHROPIC_API_KEY` en el
entorno tiene precedencia sobre CredentialStore. Nunca se incluye en YAML,
payloads de diagnostico, errores ni actividades.

Configurar el perfil no autoriza red. `NEXO_ALLOW_CLOUD_FALLBACK`, la politica
local-first y el `PermissionMode` de la conversacion siguen siendo gates
separados.

## APIs usadas

- Messages: `POST /v1/messages`, `x-api-key` y `anthropic-version: 2023-06-01`.
- Models: `GET /v1/models?limit=1000&after_id=...` con paginacion defensiva.
- Files beta: `POST /v1/files` y `DELETE /v1/files/{file_id}` con
  `anthropic-beta: files-api-2025-04-14`.

Fuentes primarias:

- [API overview, auth y version](https://platform.claude.com/docs/en/api/overview)
- [Messages API](https://platform.claude.com/docs/en/api/messages/create)
- [Streaming Messages](https://platform.claude.com/docs/en/build-with-claude/streaming)
- [Models API](https://platform.claude.com/docs/en/api/models/list)
- [Vision](https://platform.claude.com/docs/en/build-with-claude/vision)
- [PDF support](https://platform.claude.com/docs/en/build-with-claude/pdf-support)
- [Files API](https://platform.claude.com/docs/en/build-with-claude/files)
- [Files upload](https://platform.claude.com/docs/en/api/beta/files/upload)
- [Files delete](https://platform.claude.com/docs/en/api/beta/files/delete)
- [Effort](https://platform.claude.com/docs/en/build-with-claude/effort)
- [Errors](https://platform.claude.com/docs/en/api/errors)
- [API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)

## Messages y streaming

`ModelRequest.messages` acepta mensajes legacy de texto o `ModelMessage` con
bloques `TextContent` y `AttachmentContent`. Los adjuntos solo contienen ID de
attachment y conversacion, no bytes ni rutas originales.

El parser SSE procesa `message_start`, `content_block_start`,
`content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`,
`ping` y `error`. Tolera eventos futuros desconocidos, conserva deltas por
indice, recoge usage acumulado y exige `message_stop`. No espera un sentinel
`[DONE]`.

`ReasoningEffort.NONE` omite `output_config`. `low`, `medium`, `high` y `xhigh`
se envian como `output_config.effort` solo cuando el target los admite.

## Imagen y PDF

El provider valida primero la capacidad declarada del target. Imagen admite
JPEG, PNG, GIF y WebP; PDF exige `application/pdf`. Si falta la capacidad, el
delivery port o el extractor/nativo disponible, la operacion degrada con error
visible y no cambia de modelo.

`AttachmentDeliveryPort` es el unico contrato provider-facing; su nombre deja
claro que es un adapter de entrega, no el port de almacenamiento de adjuntos. El adapter
`ConversationAttachmentDeliveryAdapter` consume el port de adjuntos
(`ConversationAttachmentPort`) por `attachment_id` y `conversation_id`.
`AttachmentRef` sigue siendo autoridad del subsistema de adjuntos: el adapter no
lo copia ni persiste. Toma un snapshot de delivery,
vuelve a verificar sha256, tamano y MIME antes y despues de leer, valida los
bytes y entrega un stream temporal sin ruta original.

El wiring raiz debe crear exactamente un adapter:

```python
delivery = ConversationAttachmentDeliveryAdapter(conversation_attachment_port)
providers = ProviderRegistry.from_settings(
    settings,
    model_registry,
    ollama_client=ollama,
    attachment_port=delivery,
    egress_port=egress,
)
```

## Files, aprobacion y limpieza

Files solo se intenta cuando `AttachmentDelivery.FILES` fue solicitado. El
orden obligatorio es:

1. resolver metadata y ownership local;
2. validar capacidad y construir manifest;
3. decidir politica y registrar evidencia;
4. consumir aprobacion one-shot si aplica;
5. resolver credencial y validar bytes localmente;
6. subir, ejecutar Messages y borrar remotamente en cleanup.

`ask` y `accept_edits` devuelven `EgressApprovalRequired` antes de cualquier
request. `automatic` no muestra popup, pero solo se permite si el
`PermissionModeEgressDecisionPort` recibio una `cloud_policy` canonica que lo
autoriza y el evento `automatic_allowed` se registro. Sin esa funcion, el port
falla cerrado. Si el sink de auditoria falla, no hay egreso.

El manifest liga attachment, conversacion, provider/model, endpoint,
finalidad, retencion, delivery, display name, content digest, tamano, MIME,
PermissionMode y operation ID. La aprobacion expira y se consume una sola vez.
Para varios adjuntos se construyen y deciden todos los manifests antes del
primer POST. El grant tambien es batch: no se sube un subconjunto mientras
otro adjunto sigue pendiente.

El bridge no concede IDs recibidos de UI directamente. Captura
`EgressApprovalRequired`, lleva el Job a `awaiting_approval` con
`requires_approval=True` y llama
`ModelCaller.stage_provider_egress_approval_from_job(job, exc)`. El helper crea
el artifact server-owned con `artifact_id` aleatorio, `job_id`, provider,
conversation, attempt, manifests, expiracion y el fingerprint exacto del
batch. La UI solo devuelve ese `batch_digest`.

Tras la decision humana, el root usa el `ApprovalGate` canonico, que devuelve
un Job `running`, con `approved_at` y `requires_approval=False`. Solo entonces
llama `approve_provider_egress_from_job`, persiste el Job, y llama
`grant_provider_egress_once_from_job`. Bajo el lock del caller el artifact pasa
una sola vez de `approved` a `grant_issued`; el TTL concedido nunca supera la
expiracion del artifact y el batch completo se concede o se descarta. Al
terminar el retry el root llama
`mark_provider_egress_consumed_from_job`; para rechazo usa
`reject_provider_egress_from_job`, que revoca el batch y deja un tombstone.
Un restage terminal recibe nuevo `artifact_id`/digest, de modo que una respuesta
de UI atrasada no puede aprobarlo.

El retry debe conservar el mismo snapshot de turno; cualquier cambio de
contenido, digest, tamano o MIME invalida el fingerprint. Si la aprobacion cloud
exterior ya se consumio y el preflight Anthropic exige aprobacion de adjuntos,
`ModelCaller` restaura exactamente ese grant exterior antes de propagar
`EgressApprovalRequired`: aprobar los adjuntos y reintentar el mismo intento no
solicita de nuevo la aprobacion cloud.

Tras completar, fallar o cancelar Messages, Nexo intenta DELETE hasta tres
veces para errores transitorios. El `finally` tambien se ejecuta para
`OperationCancelled`, `KeyboardInterrupt` y `SystemExit`, conserva la excepcion
primaria y compensa todos los remote IDs conocidos. Un fallo de limpieza es
visible y nunca activa fallback a otro modelo.

La compensacion es fail-safe por lote: si borrar un elemento lanza
`KeyboardInterrupt`, `GeneratorExit`, `SystemExit` u otra `BaseException`, se
registra una categoria estable y sin mensaje sensible, se siguen intentando
todos los IDs restantes y solo despues se propaga la excepcion. Si el turno ya
tenia una excepcion primaria, cleanup nunca la reemplaza y ModelCaller conserva
esa misma instancia como non-fallback. Si no habia primaria, se propaga la
primera interrupcion de cleanup sin convertirla ni silenciarla.
Si el DELETE ya quedo sin confirmar y el sink de auditoria falla al registrar
`delete_failed`, el outcome conserva ambos hechos (`delete_not_confirmed` y
`audit_interrupted`/`audit_exception`) antes de continuar con el resto del lote.

Despues de cualquier `POST /v1/files`, un timeout, error de transporte,
respuesta invalida o HTTP no exitoso —incluidos 404/405/501— deja retencion
potencialmente desconocida. Nexo registra `retention_unknown`, termina
fail-closed con `NonFallbackProviderError`, no llama Messages y solo intenta
DELETE para IDs remotos ya confirmados. No degrada a inline usando la aprobacion
anterior. Inline solo se elige antes de cualquier POST, como delivery explicito.

Riesgo residual: Anthropic indica que Files persiste hasta delete, no participa
en Zero Data Retention y puede ser accesible por otras API keys del workspace.
Delete reduce retencion pero no prueba eliminacion fisica inmediata. Un cierre
abrupto del proceso puede impedir cleanup; la integracion raiz debe persistir
actividad suficiente para reconciliacion posterior sin guardar file IDs en
texto claro. El lock del provider es seguro dentro de un `ModelCaller`; la
integracion multi-proceso debe hacer la transicion/persistencia del artifact bajo
el fence o CAS durable del JobStore. El journal post-crash para esa
reconciliacion no esta implementado.

Las capacidades `image` y `pdf` son estaticas del wire nativo Anthropic y estan
disponibles sin consultar Models. Si Models devuelve un objeto `capabilities`
para un modelo concreto, ese objeto es autoritativo: `supported=false` revoca
los defaults nativos. `files`, esfuerzo y structured outputs solo se anuncian
cuando la respuesta los declara expresamente. Ollama no anuncia `image`
mientras su provider siga usando mensajes legacy de texto.

## Manifest exterior de cloud fallback

`CloudFallbackApprovalRequest` schema v2 es el contrato autoritativo para el
bridge, el renderer de Desktop y el catalogo de comandos. Incluso un turno text-only persiste `attachments=[]`, el
`conversation_id` exacto de `ConversationScope`, `destination`,
`retention=request` y `delivery=inline`. Con adjuntos, cada entrada conserva
solo ID/owner, nombre redactado, tamano, MIME y digest; todos deben compartir
owner, destino, retencion y un unico delivery (`auto` se canoniza a `inline`).
Un lote mixto o no representable falla cerrado antes de contacto.

El destino se toma del `base_url` del perfil y se normaliza sin query,
fragmento ni user-info. Produccion exige HTTPS; HTTP se acepta solo para
loopback de los servidores falsos. Tambien se rechaza cualquier URL cuyo path
active el redactor de secretos. `payload_hash` incluye conversacion,
destino, retencion, delivery, mensajes inmutables y manifests de adjunto;
`attempt_id` vuelve a ligar esos cuatro campos al hash. Un grant de la
conversacion A no puede registrarse ni consumirse en B.

`to_dict()` no contiene prompt, contenido, rutas, credenciales,
`preview_rendered`, `redacted_payload_preview` ni `file_paths`. `render()`
tambien usa solo el manifest seguro porque el response del approval puede
terminar en `final_result`. El parser rechaza campos desconocidos, hashes
inconsistentes, booleanos de aprobacion no estrictos y mutaciones que ya no
coincidan con `attempt_id`. `content_digest` permite roundtrip por `JobStore`
aunque el sink redacte defensivamente el alias `sha256`. Metadata estructural
como `cost_estimate`, profile, provider, model y aliases se valida antes de
persistir; un valor con patron de secreto falla cerrado.

El composition root debe usar un engine con `ConversationScope` conectado al
`FilesystemScopeResolver`; un engine legacy sin owner exacto falla cerrado. La
secuencia obligatoria es:

1. Persistir `request.to_dict()` junto con el resultado exacto de
   `model_caller.cloud_fallback_pending_action(request)` en un Job
   `awaiting_approval/requires_approval=True`.
2. Llamar `stage_cloud_fallback_approval_from_job(job, request)` antes de
   mostrar o aprobar. El metodo exige que artifact y pending action coincidan
   con owner, destino, transporte y hashes; agrega `artifact_id`, digest de
   scope y una accion server-owned ligada al Job.
3. Persistir el Job staged, mostrar a la UI solo el manifest seguro y pasar ese
   mismo Job por `ApprovalGate`.
4. Persistir el resultado y llamar
   `grant_cloud_fallback_once_from_job(approved_job)`. El metodo exige un
   `ApprovalGrant` no consumido para la accion cloud exacta, lo consume y emite
   una sola vez el grant del intento. No usa un `job.approved_at` historico como
   sustituto del consentimiento actual.

El handler de `core_turn_failures.py` aplica esta secuencia: persiste el Job en
`awaiting_approval` y llama `stage_cloud_fallback_approval_from_job` con el
snapshot durable del reintento (si no coinciden, rechaza fail-closed). Tras la
aprobacion, `runtime/approval_lifecycle.py` emite el grant con
`grant_cloud_fallback_once_from_job`.

El grant exterior sigue siendo independiente del gate interior de adjuntos
Anthropic: si este ultimo devuelve `EgressApprovalRequired` antes de red, el
grant exterior se restaura para reintentar exactamente el mismo snapshot, sin
relajar Files ni crear un segundo consentimiento.

## Pruebas offline

Las pruebas usan exclusivamente `ThreadingHTTPServer` en loopback y datos
sinteticos. Cubren texto, Models, streaming/usage, errores/timeouts, imagen/PDF,
capability gates, redaccion de key, ausencia de red antes de approval,
aprobacion multiarchivo atomica, cancelacion en cada frontera de contacto,
retencion ambigua, automatic audit, Files unavailable, delete retries/failure
y TOCTOU del adapter de entrega de adjuntos. Ningun gate usa credenciales ni
endpoints cloud reales.
