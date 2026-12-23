# Nexo Core Server: contrato de integración con VS Code

🌐 **Español** · [English](README.en.md)

Esto es un **contrato de API estable**, no una extensión publicada. Una extensión
de VS Code consume el Nexo Core Server (HTTP local en `127.0.0.1`); no embebe Nexo.

## Estabilidad

Contrato HTTP local compartido: `nexo.local_http` versión `0.2.0`. Consulta
[`docs/contracts/local-http.md`](../../docs/contracts/local-http.md) y
[`docs/contracts/integrations.md`](../../docs/contracts/integrations.md).

Los endpoints de abajo se consideran estables para extensiones. Solo hay cambios
aditivos (campos o endpoints nuevos); la semántica de los campos existentes no
cambia sin subir la versión en `GET /capabilities` → `contract.version`.

## Notas de seguridad

- El bind es solo `127.0.0.1`; la extensión no debe exponerlo hacia fuera.
- Nunca se devuelven secretos: `api_key_env` se elimina, `base_url` se redacta y
  todo el texto libre pasa por redacción.
- Las herramientas con efectos de `POST /tools/<tool>/run` necesitan aprobación y
  siguen pasando por la política de riesgo efectiva: el endpoint **no** salta
  permisos. Las herramientas de escritura normales requieren `approved: true`; las
  `confirm_strict` (destructivas o sensibles) requieren además una concesión por
  acción de un solo uso: la primera llamada responde con un `approval_grant_id` y
  la segunda lo reenvía junto a los mismos argumentos.
- `POST /workspace/open` se difiere cuando hay misiones o locks activos.

## Endpoints que debe usar la extensión

| Endpoint | Método | Propósito |
|---|---|---|
| `/health` | GET | indicador de vida y disponibilidad |
| `/capabilities` | GET | descubrimiento de funciones (tools, modelos, lsp, web, riesgo) |
| `/diagnostics` | GET | panel de problemas (lsp + tests + validación + patches) |
| `/missions/<id>/timeline` | GET | vista de actividad de la misión |
| `/missions/<id>/report?format=json` | GET | panel del reporte de la misión |
| `/tools/<tool>/run` | POST | ejecutar una herramienta gobernada (las escrituras necesitan aprobación) |
| `/workspace/open` | POST | cambiar el workspace activo (seguro o diferido) |
| `/dashboard/observability` | GET | panel de locks, conflictos y auditoría web |

## Ejemplos de payload

`POST /tools/list_dir/run`
```json
{ "args": { "path": "nexo" }, "approved": false }
```

`POST /tools/apply_patch/run` (escritura: necesita aprobación)
```json
{ "approved": true, "args": { "pending_patch": { "...": "..." } } }
```
Respuesta sin aprobación:
```json
{ "executed": false, "requires_approval": true, "risk_class": "FILE_WRITE" }
```

`POST /workspace/open`
```json
{ "path": "/abs/path/to/project" }
```
Respuesta diferida (misión activa):
```json
{ "opened": false, "deferred": true, "conflict": true,
  "reason": "hay misiones activas o locks; reapertura diferida" }
```

Los esquemas JSON en los que puede apoyarse la extensión los exporta
`nexo.integrations_contract.vscode_contract()` y están cubiertos por tests.
