# Nexo license artifact contract

🌐 [Español](license-artifact.md) · **English**

Contract: `nexo.license`
Version: `1.0`
Use: a signed JSON file that the runtime verifies locally.

This contract lives at the boundary between the commercial layer and the local
runtime. It does not describe checkout, accounts, payments or remote
subscriptions. The commercial layer issues the artifact; Nexo only imports it,
verifies it and applies local entitlements.

## Signed document

```json
{
  "schema": "nexo.license",
  "version": "1.0",
  "algorithm": "ed25519",
  "key_id": "prod-2026-q3",
  "payload": {},
  "signature": "base64url-ed25519-signature"
}
```

The signature is computed over `payload` serialized as canonical JSON:

- `sort_keys=true`
- compact separators `(",", ":")`
- UTF-8

## Payload

Base fields:

```json
{
  "license_id": "lic_...",
  "customer_id": "cus_...",
  "edition": "professional",
  "license_type": "license",
  "status": "active",
  "issued_at": "2026-07-03T00:00:00Z",
  "not_before": "2026-07-03T00:00:00Z",
  "expires_at": "2027-07-03T00:00:00Z",
  "offline_grace_days": 14,
  "installation_id_sha256": "64-char-hex",
  "features": {},
  "limits": {}
}
```

Fields required by commercial issuing:

- `license_id`
- `customer_id`
- `edition`
- `license_type`
- `status`
- `issued_at`

Optional fields:

- `not_before`
- `expires_at`
- `offline_grace_days`
- `installation_id_sha256`
- `features`
- `limits`

## Editions and types

`edition` accepts the current runtime editions:

- `free`
- `personal`
- `professional`
- `enterprise`

The commercial layer must not issue `edition=free` except for fixtures or
support. Free normally exists as the absence of an artifact.

Normative `license_type` for the commercial layer:

- `license`
- `subscription`
- `trial`
- `free` only for Free snapshots/fixtures

The runtime keeps the `license_type` string in the snapshot and exposes
`KNOWN_LICENSE_TYPES` (`license`, `subscription`, `trial`, `free`) in
`nexo/licensing.py`. A `subscription` without `expires_at` produces the advisory
notice "suscripcion sin expires_at: la emision comercial debe fijar expiracion"
without degrading or invalidating. A `license_type` outside the enum is kept and
shown as is; the commercial issuer is the one that validates it. `license_type`
is visible in `/license status` (CLI/slash) and travels in the HTTP payload of
`GET /license/status`.

## Commercial combinations v1

| Plan | `edition` | `license_type` | `expires_at` | `offline_grace_days` |
|---|---|---|---|---:|
| Free | `free` without artifact | `free` snapshot/fixture only | Not applicable | 0 |
| Personal | `personal` | `license` | No | 0 |
| Professional | `professional` | `license` | No | 0 |
| Enterprise | `enterprise` | `license` | No | 0 |
| Enterprise subscription | `enterprise` | `subscription` | Yes, mandatory | 30 |
| Operational trial | `professional` | `trial` | Yes, mandatory | 0 |

Modeling rule: `Enterprise subscription` is not a fifth runtime edition. It is
modeled as `edition=enterprise` + `license_type=subscription`.

## Installation binding

`installation_id_sha256` is optional. When present, it binds the license to the
local installation. The user gets that value with:

- `nexo license activation`
- `/license activation`
- `GET /license/activation`

The fingerprint is the SHA-256 of the local installation id, not a reusable
secret.

## Public keys

The runtime accepts public keys through:

- `NEXO_LICENSE_PUBLIC_KEYS`: JSON in an environment variable.
- `NEXO_LICENSE_PUBLIC_KEYS_FILE`: path to a JSON file.
- `NEXO_LICENSE_PUBLIC_KEY` + `NEXO_LICENSE_KEY_ID`: a single key.
- `nexo/license_public_keys.json`: packaged file for commercial builds.

Private keys are not embedded in the runtime, repo, wheel, installer, logs or
normal CI.

## Enforcement

Enforcement mode (`license_enforcement_mode()` in `nexo/licensing.py`):

- `NEXO_LICENSE_ENFORCEMENT=1|true|yes|on` -> `enforced`.
- `NEXO_LICENSE_ENFORCEMENT` with any other value (for example
  `0|false|no|off`) -> `advisory` (explicit kill switch).
- Variable absent -> `enforced` if there are packaged public keys in
  `nexo/license_public_keys.json`; `advisory` if that file is empty or invalid.
- In `advisory` the entitlements are visible but do not block, useful for
  development and auditing.
- `status_payload()` exposes `enforcement.mode` and `enforcement.env` today;
  also exposing `enforcement.source` (`env`, `packaged_keys` or `default`) is
  still pending.
- The first real enforcement is `limits.max_persistent_jobs` in
  `AgentRuntime.create_job`.

The difference between a dev build and a commercial build must be the packaged
public keys file, not a server or checkout inside Nexo.

## Limit semantics

`limits.max_persistent_jobs` applies when a persistent mission/job is created and
only counts open jobs that can still consume execution. Jobs in `completed`,
`failed`, `cancelled` or `blocked` stay as local history or a stopped state and do
not consume the commercial creation limit. Active states such as `queued`,
`planning`, `running`, `awaiting_approval`, `awaiting_user_decision`,
`validating` and `repairing` do consume the limit while they stay open.

v1 semantics for additional limits:

- `max_parallel_missions`: integrated, applied in the runtime. It only counts
  BACKGROUND MISSIONS in executing states (`planning`/`running`/`validating`/
  `repairing`); foreground conversational turn jobs (marked with
  `artifacts.foreground_turn`) do NOT consume a slot, so the chat is not
  throttled under Free. Active missions are not throttled; new `queued` ones are
  deferred and the re-entries (approve/resume/answer) of a background mission are
  blocked while the slot is full. Only in enforcement; in advisory it never blocks.
- `max_report_exports`: integrated in the runtime, per UTC calendar month, with
  an atomic check+increment reservation. Corruption of the local counter fails
  open. Honest scope note: today the gate lives in `ReportGenerator.generate()`
  (ad-hoc export), which still has NO user surface (CLI/HTTP) that invokes it; the
  basic mission report (`generate_mission_report`) is never gated. The limit is
  correct but inert for the user until an export surface exposes it; it must not
  be declared "in use" before that.
- `max_active_repositories`: local `active_repos.json` registry next to the
  license (`nexo repos`). An already active repo is never blocked; a new repo is
  limited. If the registry gets corrupted and a limit applies, registering new
  repos fails closed (the file is set aside as `.corrupt`); without an applicable
  limit it never blocks.
- `allowed_users`: contractual; there is no multi-user runtime.
- `allowed_machines`: contractual/binding; do not invent infrastructure.

## Features and no-gate

v1 technical gates:

- `cloud_profiles`
- `advanced_reports`

Contractual or visible without a v1 technical gate:

- `commercial_use`
- `priority_support`
- `enterprise_offline_activation`
- `local_app_full` until the full desktop app exists.

Never gate:

- chat/core;
- patches;
- basic missions;
- local models;
- CLI;
- local HTTP;
- basic console;
- basic mission report (`report.md`/`report.json`);
- MCP;
- worktrees;
- `reasoning_effort=xhigh`;
- embeddings;
- TUI;
- RAG/memory.

## Tolerance and degradation

- Invalid signature, unsupported algorithm, wrong schema or missing key: the
  license is not verifiable and degrades to Free.
- Non-active `status`, a future `not_before` or an `expires_at` expired outside
  the grace period: `effective_edition=free` with an actionable message.
- If an expired license is within `offline_grace_days`, the effective status is
  `grace`.
- `features` and `limits` overrides only apply when
  `effective_edition == edition`.
- The commercial layer must issue strictly; the runtime verifies locally and
  degrades honestly when applicable.
