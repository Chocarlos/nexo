# Contrato del artefacto de licencia de Nexo

🌐 **Español** · [English](license-artifact.en.md)

Contrato: `nexo.license`
Version: `1.0`
Uso: archivo JSON firmado que el runtime verifica localmente.

Este contrato vive en la frontera entre la capa comercial y el runtime local.
No describe checkout, cuentas, pagos ni suscripciones remotas. La capa comercial
emite el artefacto; Nexo solo lo importa, verifica y aplica entitlements locales.

## Documento firmado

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

La firma se calcula sobre `payload` serializado como JSON canonico:

- `sort_keys=true`
- separadores compactos `(",", ":")`
- UTF-8

## Payload

Campos base:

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

Campos requeridos por la emision comercial:

- `license_id`
- `customer_id`
- `edition`
- `license_type`
- `status`
- `issued_at`

Campos opcionales:

- `not_before`
- `expires_at`
- `offline_grace_days`
- `installation_id_sha256`
- `features`
- `limits`

## Ediciones y tipos

`edition` acepta las ediciones runtime actuales:

- `free`
- `personal`
- `professional`
- `enterprise`

La capa comercial no debe emitir `edition=free` salvo fixtures o soporte. Free
normalmente existe como ausencia de artefacto.

`license_type` normativo para la capa comercial:

- `license`
- `subscription`
- `trial`
- `free` solo para snapshots/fixtures Free

El runtime conserva el string de `license_type` en el snapshot y expone
`KNOWN_LICENSE_TYPES` (`license`, `subscription`, `trial`, `free`) en
`nexo/licensing.py`. Una `subscription` sin `expires_at` produce el
aviso advisory "suscripcion sin expires_at: la emision comercial debe fijar
expiracion" sin degradar ni invalidar. Un `license_type` fuera del enum se
conserva y se muestra tal cual; el emisor comercial es quien valida.
`license_type` es visible en `/license status` (CLI/slash) y viaja en el
payload HTTP de `GET /license/status`.

## Combinaciones comerciales v1

| Plan | `edition` | `license_type` | `expires_at` | `offline_grace_days` |
|---|---|---|---|---:|
| Free | `free` sin artefacto | `free` solo snapshot/fixture | No aplica | 0 |
| Personal | `personal` | `license` | No | 0 |
| Professional | `professional` | `license` | No | 0 |
| Enterprise | `enterprise` | `license` | No | 0 |
| Enterprise subscription | `enterprise` | `subscription` | Si, obligatorio | 30 |
| Trial operacional | `professional` | `trial` | Si, obligatorio | 0 |

Regla de modelado: `Enterprise subscription` no es una quinta edicion runtime.
Se modela como `edition=enterprise` + `license_type=subscription`.

## Binding de instalacion

`installation_id_sha256` es opcional. Cuando existe, liga la licencia a la
instalacion local. El usuario obtiene ese valor con:

- `nexo license activation`
- `/license activation`
- `GET /license/activation`

La huella es SHA-256 del installation id local, no un secreto reutilizable.

## Llaves publicas

El runtime acepta llaves publicas por:

- `NEXO_LICENSE_PUBLIC_KEYS`: JSON en variable de entorno.
- `NEXO_LICENSE_PUBLIC_KEYS_FILE`: ruta a JSON.
- `NEXO_LICENSE_PUBLIC_KEY` + `NEXO_LICENSE_KEY_ID`: una sola llave.
- `nexo/license_public_keys.json`: archivo empaquetado para builds comerciales.

No se embeben llaves privadas en el runtime, repo, wheel, installer, logs ni CI
normal.

## Enforcement

Modo de enforcement (`license_enforcement_mode()` en `nexo/licensing.py`):

- `NEXO_LICENSE_ENFORCEMENT=1|true|yes|on` -> `enforced`.
- `NEXO_LICENSE_ENFORCEMENT` con cualquier otro valor (por ejemplo
  `0|false|no|off`) -> `advisory` (kill-switch explicito).
- Variable ausente -> `enforced` si hay llaves publicas empaquetadas en
  `nexo/license_public_keys.json`; `advisory` si ese archivo esta vacio o es
  invalido.
- En `advisory` los entitlements son visibles pero no bloquean, util para
  desarrollo y auditoria.
- `status_payload()` expone hoy `enforcement.mode` y `enforcement.env`; exponer
  tambien `enforcement.source` (`env`, `packaged_keys` o `default`) sigue
  pendiente.
- El primer enforcement real es `limits.max_persistent_jobs` en
  `AgentRuntime.create_job`.

La diferencia entre build dev y build comercial debe ser el archivo de llaves
publicas empaquetado, no un servidor ni checkout dentro de Nexo.

## Semantica de limites

`limits.max_persistent_jobs` se aplica al crear una mision/job persistente y
cuenta solo jobs abiertos que aun pueden consumir ejecucion. Jobs en
`completed`, `failed`, `cancelled` o `blocked` quedan como historial local o
estado detenido y no consumen el limite comercial de creacion. Estados activos
como `queued`, `planning`, `running`, `awaiting_approval`,
`awaiting_user_decision`, `validating` y `repairing` si consumen el limite
mientras sigan abiertos.

Semantica v1 para limits adicionales:

- `max_parallel_missions`: integrado, se aplica en el runtime. Cuenta solo
  MISIONES DE FONDO en estados ejecutantes (`planning`/`running`/`validating`/
  `repairing`); los turn-jobs conversacionales de primer plano (marcados con
  `artifacts.foreground_turn`) NO consumen slot, para no estrangular el chat bajo
  Free. Las misiones activas no se estrangulan; las nuevas `queued` se difieren y
  las re-entradas (approve/resume/answer) de una mision de fondo se bloquean
  mientras el slot este lleno. Solo en enforcement; en advisory nunca bloquea.
- `max_report_exports`: integrado en el runtime, por mes calendario UTC,
  reserva atomica check+increment. Corrupcion del contador local falla abierto.
  Nota de alcance honesta: hoy el gate vive en `ReportGenerator.generate()`
  (export ad-hoc), que aun NO tiene una superficie de usuario (CLI/HTTP) que lo
  invoque; el report basico de mision (`generate_mission_report`) nunca se gatea.
  El limite es correcto pero inerte de cara al usuario hasta que una superficie
  de export lo exponga; no debe declararse "en uso" antes de eso.
- `max_active_repositories`: registro local `active_repos.json` junto a la
  licencia (`nexo repos`). Repo ya activo nunca se bloquea; repo nuevo se limita.
  Si el registro se corrompe y hay limite aplicable, registrar repos nuevos falla
  cerrado (el archivo se aparta como `.corrupt`); sin limite aplicable nunca
  bloquea.
- `allowed_users`: contractual; no hay runtime multiusuario.
- `allowed_machines`: contractual/binding; no inventar infraestructura.

## Features y no-gate

Gates tecnicos v1:

- `cloud_profiles`
- `advanced_reports`

Contractual o visible sin gate tecnico v1:

- `commercial_use`
- `priority_support`
- `enterprise_offline_activation`
- `local_app_full` hasta que exista la app desktop completa.

Nunca gatear:

- chat/core;
- patches;
- misiones basicas;
- modelos locales;
- CLI;
- HTTP local;
- consola basica;
- report basico de mision (`report.md`/`report.json`);
- MCP;
- worktrees;
- `reasoning_effort=xhigh`;
- embeddings;
- TUI;
- RAG/memoria.

## Tolerancia y degradacion

- Firma invalida, algoritmo no soportado, schema incorrecto o llave ausente:
  licencia no verificable y degradacion a Free.
- `status` no activo, `not_before` futuro o `expires_at` vencido fuera de grace:
  `effective_edition=free` con mensaje accionable.
- Si una licencia vencida esta dentro de `offline_grace_days`, el status
  efectivo es `grace`.
- Overrides de `features` y `limits` solo aplican cuando
  `effective_edition == edition`.
- La capa comercial debe emitir estricto; el runtime verifica localmente y
  degrada de forma honesta cuando corresponde.
