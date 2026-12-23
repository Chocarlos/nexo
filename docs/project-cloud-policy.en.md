# Per-project cloud policy

🌐 [Español](project-cloud-policy.md) · **English**

The engine checks the active project's policy before selecting cloud, before
sending a call (even an approved one) and before each cloud healthcheck. The
project can only restrict: without a saved policy (or without an open project) the
global configuration is inherited. A disabled policy, one with stale consent or
an unreadable one blocks cloud. An enabled policy never relaxes
`NEXO_ALLOW_CLOUD_FALLBACK=0` or `NEXO_MODEL_PRIVACY_MODE=privacy_strict`. The
approval of each attempt according to the global policy is also kept.

The authenticated HTTP API that manages the project offers:

- `GET /conversation/cloud-policy`: current policy and consent version.
- `POST /conversation/cloud-policy` with `{"enabled": false}`: revokes the
  permission.
- To enable it, send `enabled: true` and `consent_version` equal to the version
  returned by GET, after showing it and getting the user's consent. Without that
  version it returns 409 with `requires_reconsent: true`.

The permission is stored in the ConversationScopeStore private root under
`projects/<project_id>/cloud-policy.json` and is re-read at every gate, without a
consent cache. ModelCaller callers without a conversation resolver only apply the
global policy. GET reports `configured`/`inherits_global`. A caller with its own
scope can set `Settings.project_cloud_data_root`.
