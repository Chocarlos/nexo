# Native Anthropic provider

🌐 [Español](anthropic-provider.md) · **English**

Nexo integrates Anthropic with `requests`, without an SDK and without implicit
cloud contact. In production the provider only accepts `https://api.anthropic.com`;
HTTP is limited to loopback for fake test servers. Redirects are disabled.

## Configuration

```yaml
cloud_fallback:
  provider: anthropic
  model: <model-id-from-v1-models>
  enabled: true
  base_url: https://api.anthropic.com
  api_key_env: ANTHROPIC_API_KEY
```

The credential is obtained with `resolve_api_key`. `ANTHROPIC_API_KEY` in the
environment takes precedence over the CredentialStore. It is never included in
YAML, diagnostic payloads, errors or activities.

Configuring the profile does not authorize the network.
`NEXO_ALLOW_CLOUD_FALLBACK`, the local-first policy and the conversation's
`PermissionMode` remain separate gates.

## APIs used

- Messages: `POST /v1/messages`, `x-api-key` and `anthropic-version: 2023-06-01`.
- Models: `GET /v1/models?limit=1000&after_id=...` with defensive pagination.
- Files beta: `POST /v1/files` and `DELETE /v1/files/{file_id}` with
  `anthropic-beta: files-api-2025-04-14`.

Primary sources:

- [API overview, auth and version](https://platform.claude.com/docs/en/api/overview)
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

## Messages and streaming

`ModelRequest.messages` accepts legacy text messages or `ModelMessage` with
`TextContent` and `AttachmentContent` blocks. Attachments only contain the
attachment and conversation IDs, not bytes or original paths.

The SSE parser processes `message_start`, `content_block_start`,
`content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`,
`ping` and `error`. It tolerates unknown future events, keeps deltas by index,
collects the accumulated usage and requires `message_stop`. It does not wait for
a `[DONE]` sentinel.

`ReasoningEffort.NONE` omits `output_config`. `low`, `medium`, `high` and `xhigh`
are sent as `output_config.effort` only when the target supports them.

## Image and PDF

The provider first validates the target's declared capability. Images accept
JPEG, PNG, GIF and WebP; PDF requires `application/pdf`. If the capability, the
delivery port or the available extractor/native path is missing, the operation
degrades with a visible error and does not switch models.

`AttachmentDeliveryPort` is the only provider-facing contract; its name makes
clear it is a delivery adapter, not the attachment storage port. The
`ConversationAttachmentDeliveryAdapter` consumes the attachment port
(`ConversationAttachmentPort`) by `attachment_id` and `conversation_id`.
`AttachmentRef` remains the authority of the attachment subsystem: the adapter
does not copy or persist it. It takes a delivery snapshot, re-checks sha256, size
and MIME before and after reading, validates the bytes and delivers a temporary
stream without the original path.

The root wiring must create exactly one adapter:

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

## Files, approval and cleanup

Files is only attempted when `AttachmentDelivery.FILES` was requested. The
mandatory order is:

1. resolve local metadata and ownership;
2. validate the capability and build the manifest;
3. decide the policy and record evidence;
4. consume the one-shot approval if applicable;
5. resolve the credential and validate the bytes locally;
6. upload, run Messages and delete remotely during cleanup.

`ask` and `accept_edits` return `EgressApprovalRequired` before any request.
`automatic` shows no popup, but it is only allowed if the
`PermissionModeEgressDecisionPort` received a canonical `cloud_policy` that
authorizes it and the `automatic_allowed` event was recorded. Without that
function, the port fails closed. If the audit sink fails, there is no egress.

The manifest binds attachment, conversation, provider/model, endpoint, purpose,
retention, delivery, display name, content digest, size, MIME, PermissionMode and
operation ID. The approval expires and is consumed only once. For several
attachments every manifest is built and decided before the first POST. The grant
is also batch-wide: a subset is not uploaded while another attachment is still
pending.

The bridge does not grant IDs received from the UI directly. It catches
`EgressApprovalRequired`, moves the Job to `awaiting_approval` with
`requires_approval=True` and calls
`ModelCaller.stage_provider_egress_approval_from_job(job, exc)`. The helper
creates the server-owned artifact with a random `artifact_id`, `job_id`,
provider, conversation, attempt, manifests, expiry and the exact fingerprint of
the batch. The UI only returns that `batch_digest`.

After the human decision, the root uses the canonical `ApprovalGate`, which
returns a `running` Job with `approved_at` and `requires_approval=False`. Only
then does it call `approve_provider_egress_from_job`, persist the Job, and call
`grant_provider_egress_once_from_job`. Under the caller's lock the artifact moves
only once from `approved` to `grant_issued`; the granted TTL never exceeds the
artifact's expiry and the whole batch is granted or discarded. When the retry
ends the root calls `mark_provider_egress_consumed_from_job`; for a rejection it
uses `reject_provider_egress_from_job`, which revokes the batch and leaves a
tombstone. A terminal restage gets a new `artifact_id`/digest, so a late UI
answer cannot approve it.

The retry must keep the same turn snapshot; any change in content, digest, size
or MIME invalidates the fingerprint. If the outer cloud approval was already
consumed and the Anthropic preflight requires attachment approval, `ModelCaller`
restores exactly that outer grant before propagating `EgressApprovalRequired`:
approving the attachments and retrying the same attempt does not ask for the
cloud approval again.

After Messages completes, fails or is cancelled, Nexo tries DELETE up to three
times for transient errors. The `finally` also runs for `OperationCancelled`,
`KeyboardInterrupt` and `SystemExit`, keeps the primary exception and compensates
every known remote ID. A cleanup failure is visible and never triggers fallback
to another model.

Compensation is fail-safe per batch: if deleting one item raises
`KeyboardInterrupt`, `GeneratorExit`, `SystemExit` or another `BaseException`, a
stable category without a sensitive message is recorded, all remaining IDs are
still attempted and only then is the exception propagated. If the turn already
had a primary exception, cleanup never replaces it and ModelCaller keeps that
same instance as non-fallback. If there was no primary, the first cleanup
interruption is propagated without converting or silencing it. If the DELETE was
left unconfirmed and the audit sink fails while recording `delete_failed`, the
outcome keeps both facts (`delete_not_confirmed` and
`audit_interrupted`/`audit_exception`) before continuing with the rest of the
batch.

After any `POST /v1/files`, a timeout, transport error, invalid response or
unsuccessful HTTP status (including 404/405/501) leaves the retention
potentially unknown. Nexo records `retention_unknown`, ends fail-closed with
`NonFallbackProviderError`, does not call Messages and only tries DELETE for
remote IDs already confirmed. It does not degrade to inline using the previous
approval. Inline is only chosen before any POST, as an explicit delivery.

Residual risk: Anthropic states that Files persists until deleted, does not take
part in Zero Data Retention and may be reachable by other API keys of the
workspace. Delete reduces retention but does not prove immediate physical
deletion. An abrupt process exit can prevent cleanup; the root integration must
persist enough activity for later reconciliation without storing file IDs in
plain text. The provider's lock is safe within one `ModelCaller`; the
multi-process integration must perform the artifact transition/persistence under
the JobStore's durable fence or CAS. The post-crash journal for that
reconciliation is not implemented.

The `image` and `pdf` capabilities are static in the native Anthropic wire and
are available without querying Models. If Models returns a `capabilities` object
for a specific model, that object is authoritative: `supported=false` revokes the
native defaults. `files`, effort and structured outputs are only announced when
the response declares them explicitly. Ollama does not announce `image` while its
provider keeps using legacy text messages.

## Outer cloud fallback manifest

`CloudFallbackApprovalRequest` schema v2 is the authoritative contract for the
bridge, the Desktop renderer and the command catalog. Even a text-only turn
persists `attachments=[]`, the exact `conversation_id` of the
`ConversationScope`, `destination`, `retention=request` and `delivery=inline`.
With attachments, each entry keeps only ID/owner, redacted name, size, MIME and
digest; all of them must share owner, destination, retention and a single
delivery (`auto` is canonicalized to `inline`). A mixed or unrepresentable batch
fails closed before contact.

The destination is taken from the profile's `base_url` and normalized without
query, fragment or user-info. Production requires HTTPS; HTTP is only accepted
for the fake servers' loopback. Any URL whose path triggers the secret redactor
is also rejected. `payload_hash` includes conversation, destination, retention,
delivery, immutable messages and attachment manifests; `attempt_id` binds those
four fields to the hash again. A grant from conversation A cannot be registered
or consumed in B.

`to_dict()` contains no prompt, content, paths, credentials,
`preview_rendered`, `redacted_payload_preview` or `file_paths`. `render()` also
uses only the safe manifest because the approval response may end up in
`final_result`. The parser rejects unknown fields, inconsistent hashes,
non-strict approval booleans and mutations that no longer match `attempt_id`.
`content_digest` allows a roundtrip through `JobStore` even if the sink
defensively redacts the `sha256` alias. Structural metadata such as
`cost_estimate`, profile, provider, model and aliases is validated before being
persisted; a value with a secret pattern fails closed.

The composition root must use an engine with a `ConversationScope` connected to
the `FilesystemScopeResolver`; a legacy engine without an exact owner fails
closed. The mandatory sequence is:

1. Persist `request.to_dict()` together with the exact result of
   `model_caller.cloud_fallback_pending_action(request)` in an
   `awaiting_approval/requires_approval=True` Job.
2. Call `stage_cloud_fallback_approval_from_job(job, request)` before showing or
   approving. The method requires the artifact and the pending action to match in
   owner, destination, transport and hashes; it adds the `artifact_id`, the scope
   digest and a server-owned action bound to the Job.
3. Persist the staged Job, show the UI only the safe manifest and pass that same
   Job through `ApprovalGate`.
4. Persist the result and call
   `grant_cloud_fallback_once_from_job(approved_job)`. The method requires an
   unconsumed `ApprovalGrant` for the exact cloud action, consumes it and issues
   the attempt's grant only once. It does not use a historical `job.approved_at`
   as a substitute for current consent.

The `core_turn_failures.py` handler applies this sequence: it persists the Job in
`awaiting_approval` and calls `stage_cloud_fallback_approval_from_job` with the
retry's durable snapshot (if they do not match, it rejects fail-closed). After
approval, `runtime/approval_lifecycle.py` issues the grant with
`grant_cloud_fallback_once_from_job`.

The outer grant remains independent of the inner Anthropic attachment gate: if
the latter returns `EgressApprovalRequired` before the network, the outer grant
is restored to retry exactly the same snapshot, without relaxing Files or
creating a second consent.

## Offline tests

The tests use only `ThreadingHTTPServer` on loopback and synthetic data. They
cover text, Models, streaming/usage, errors/timeouts, image/PDF, capability
gates, key redaction, no network before approval, atomic multi-file approval,
cancellation at every contact boundary, ambiguous retention, automatic audit,
Files unavailable, delete retries/failure and the TOCTOU of the attachment
delivery adapter. No gate uses real credentials or cloud endpoints.
