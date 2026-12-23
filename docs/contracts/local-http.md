# Contrato HTTP local

🌐 **Español** · [English](local-http.en.md)

Contrato: `nexo.local_http`
Version: `0.2.0`
Bind: `127.0.0.1` solamente.

Este contrato describe la API local de Nexo para clientes internos, dashboard y futuras integraciones. La fuente de verdad de la version es `nexo.http_contracts.HTTP_CONTRACT_VERSION` (hoy `0.2.0`): los campos nuevos pueden agregarse de forma aditiva, pero cambiar el significado de un campo estable requiere bump de version.

## Principios

- El servidor HTTP no escucha en interfaces externas. `host=""` se rechaza
  fail-closed porque en `HTTPServer` equivale a bind wildcard.
- Todas las rutas de datos y mutacion requieren token, incluido `start_server` embebido sin token explicito.
  Usa `Authorization: Bearer <token>` o `X-Nexo-Token: <token>`; el token
  proviene de `NEXO_HTTP_TOKEN` o del valor efimero impreso al arrancar.
- Excepcion beta/piloto: `GET /console` y el bootstrap sin datos de
  `GET /dashboard` pueden servirse sin header solo desde loopback como HTML
  local. Ese HTML no embebe el bearer; la pagina pide el token impreso por la
  CLI y lo mantiene solo en memoria de pagina para llamar los endpoints reales
  con `Authorization: Bearer <token>`. Las rutas de datos/mutacion, incluido
  `/dashboard/data`, siguen token-gated. Clientes nuevos deben tolerar flujos
  aun mas estrictos (one-time token, pairing local o token manual) sin cambio
  de semantica de los endpoints de datos.
- Ningun endpoint debe exponer secretos, patches completos o contenido sensible sin redaccion.
- Los endpoints de escritura no saltan approvals ni risk policy.
- Los errores se devuelven como JSON con la forma minima `{ "error": "mensaje" }`.
- `GET /health` y `GET /capabilities` exponen nombre y version del contrato.

## Endpoints estables

La fuente de verdad en codigo es `nexo.http_contracts.HTTP_STABLE_ENDPOINTS`.

| Metodo | Ruta | Dominio |
|---|---|---|
| GET | `/health` | health |
| GET | `/capabilities` | health |
| GET | `/workspace` | workspace |
| GET | `/diagnostics` | diagnostics |
| GET | `/models` | models |
| GET | `/models/status` | models |
| GET | `/models/providers` | models |
| GET | `/models/selection` | models |
| GET | `/security/policy` | security |
| GET | `/license/status` | license |
| GET | `/license/activation` | license |
| GET | `/plugins` | plugins |
| GET | `/skills` | skills |
| GET | `/extras` | extras |
| GET | `/worktrees` | git |
| POST | `/worktrees` | git |
| GET | `/dashboard` | observability |
| GET | `/console` | observability |
| GET | `/dashboard/data` | observability |
| GET | `/dashboard/observability` | observability |
| GET | `/dashboard/run-tree` | observability |
| GET | `/graph-status` | graph |
| GET | `/graph/impact` | graph |
| GET | `/graph/subgraph` | graph |
| GET | `/jobs` | runtime |
| GET | `/missions` | runtime |
| GET | `/approvals` | approvals |
| GET | `/events` | events |
| GET | `/conflicts` | conflicts |
| GET | `/missions/<id>/timeline` | runtime |
| GET | `/missions/<id>/report` | runtime |
| POST | `/jobs` | runtime |
| POST | `/missions` | runtime |
| POST | `/workspace/open` | workspace |
| POST | `/models/switch` | models |
| POST | `/models/selection` | models |
| POST | `/models/benchmark` | models |
| POST | `/models/provider/<alias>/test` | models |
| POST | `/security/policy/check` | security |
| POST | `/license/import` | license |
| POST | `/license/clear` | license |
| POST | `/tools/<tool>/run` | tools |
| POST | `/approvals/<id>/approve` | approvals |
| POST | `/approvals/<id>/reject` | approvals |
| POST | `/missions/<id>/cancel` | runtime |
| POST | `/missions/<id>/resume` | runtime |
| POST | `/missions/<id>/decision` | runtime |
| POST | `/conflicts/<id>/resolve` | conflicts |
| GET | `/context/capabilities` | context |
| GET | `/context/items` | context |
| POST | `/context/items` | context |
| POST | `/context/items/<id>/delete` | context |
| GET | `/conversation` | conversation |
| POST | `/conversation/permission` | conversation |
| POST | `/conversation/working-directories` | conversation |
| POST | `/conversation/project` | conversation |
| POST | `/searches/<id>/cancel` | tools |

## Endpoints internos y auxiliares

La fuente de verdad en codigo es `nexo.http_contracts.HTTP_INTERNAL_ENDPOINTS`.
Siguen token-gated y no deben eliminarse sin migracion, pero no son la superficie
primaria para clientes nuevos.

| Metodo | Ruta | Dominio |
|---|---|---|
| GET | `/status` | runtime |
| GET | `/metrics` | observability |
| GET | `/dream/status` | observability |
| GET | `/dream-status` | observability |
| GET | `/web/audit` | tools |
| GET | `/web-audit` | tools |
| GET | `/conflicts/<id>` | conflicts |
| GET | `/missions/<id>` | runtime |
| GET | `/missions/<id>/events` | runtime |
| GET | `/missions/<id>/artifacts` | runtime |
| GET | `/missions/<id>/validation` | runtime |
| GET | `/missions/<id>/conflicts` | runtime |
| GET | `/missions/<id>/diff` | runtime |
| GET | `/missions/<id>/checkpoints` | runtime |
| GET | `/missions/<id>/checkpoints/<chk>/preview` | runtime |
| GET | `/reports/<job>/<file>` | observability |
| POST | `/tick` | runtime |

`/jobs/<id>/...` es alias de `/missions/<id>/...`. `GET /tick` no ejecuta mutaciones y responde 405. `POST /tick` corre el tick fuera de la hebra HTTP: responde 200 + snapshot si termina en ~2 s o 202 + `{"status": "tick_en_curso", "runtime": <status>}` si sigue en curso (ticks concurrentes se fusionan). Cualquier ruta cuyo handler necesite el lock del runtime mientras otro hilo lo retiene responde 503 con `Retry-After: 2` y `{"error": "runtime ocupado: ..."}` en lugar de bloquear la API. Excepcion: `POST /missions/<id>/cancel` no responde 503; si no obtiene el lock en la espera acotada registra una solicitud de cancelacion y responde 202 `{"job_id": "...", "status": "cancelling"}` (sin mutar el job store desde la hebra HTTP). Si el job es el activo se dispara la cancelacion cooperativa del paso LLM; el hilo del tick aplica la solicitud (conflictos, locks, eventos) al terminar o abortar el paso, o al inicio del siguiente `run_next` si el job estaba en cola. Limite conocido: sin daemon de ticks (`nexo run` sin `--daemon`), si el lock lo retenia otra operacion (por ejemplo un turno del engine) y el job no era el activo, la solicitud queda pendiente hasta el proximo `POST /tick` o `run_next`; mientras tanto `/missions/<id>` sigue mostrando el estado anterior. Repetir `POST /missions/<id>/cancel` con el lock libre la aplica de forma sincrona (200). No se aplica al liberar el lock mas externo porque eso ejecutaria la finalizacion de la cancelacion (conflictos, locks, cleanup de worktree, eventos) como efecto lateral de cualquier metodo `@synchronized`, en el hilo de un turno ajeno. Con el lock libre sigue siendo sincrona: 200 + job cancelado. Un job terminal o inexistente mantiene 400/404 en ambos casos; los clientes deben tratar 202 como "cancelacion aceptada" y consultar `/missions/<id>`.

## Shapes protegidos

`/health`:

```json
{
  "status": "ok",
  "runtime_ready": true,
  "workspace_open": true,
  "version": "0.2.0",
  "contract": {"name": "nexo.local_http", "version": "0.2.0"},
  "timestamp": "2026-06-16T23:57:20Z"
}
```

`/capabilities`:

```json
{
  "contract": {
    "name": "nexo.local_http",
    "version": "0.2.0",
    "stable_endpoints": []
  },
  "model_routing_policy": {},
  "web_tools": {},
  "mcp": {
    "transports": ["in-process", "stdio"],
    "stdio_entrypoint": {"command": "python", "args": ["-m", "nexo.mcp_server"]},
    "tools_opt_in_args": ["--enable"]
  },
  "editor_mcp": {
    "transport": "stdio",
    "server_name": "nexo",
    "provider_boundary": {
      "opencode_is_model_provider": false,
      "cursor_is_model_provider": false
    },
    "editors": []
  }
}
```

`/models`:

```json
{
  "models": {},
  "selection": {},
  "egress_policy": {
    "local_only_now": true,
    "cloud_fallback_allowed": false,
    "cloud_requires_approval": false
  }
}
```

Cada perfil bajo `models` distingue:

- `configuration_ready`: el perfil esta habilitado y tiene los campos minimos.
- `runtime_ready`: compatibilidad historica; en `/models` representa readiness
  de configuracion, no una llamada viva al provider.
- `runtime_health_checked`: `false` en `/models`; usa `/models/providers` para
  health vivo del provider.
- `runtime_health_error`: error redaccionado cuando un payload con health vivo
  lo incluya.

`/models/status`:

```json
{
  "selection": {
    "mode": "manual",
    "default_backend": "local_cpp",
    "allow_runtime_switching": true
  },
  "active": {
    "alias": "local_cpp",
    "provider": "llamacpp",
    "model": "qwen.gguf"
  },
  "providers": []
}
```

`/license/status`:

```json
{
  "edition": "free",
  "effective_edition": "free",
  "status": "free",
  "source": "default_free",
  "license_type": "free",
  "local_first": true,
  "degraded_to_free": false,
  "enforcement": {"mode": "enforced", "env": "NEXO_LICENSE_ENFORCEMENT"},
  "verification": {},
  "entitlements": {
    "edition": "free",
    "features": {
      "cli": true,
      "local_http": true,
      "local_app_basic": true,
      "local_app_full": false,
      "commercial_use": false
    },
    "limits": {
      "max_active_repositories": 1,
      "max_parallel_missions": 1
    }
  },
  "messages": []
}
```

`/license/activation`:

```json
{
  "schema": "nexo.activation_request",
  "version": "1.0",
  "license_schema": "nexo.license",
  "license_version": "1.0",
  "installation_id_sha256": "64-char-hex",
  "binding_field": "installation_id_sha256"
}
```

`POST /license/import` recibe `{ "license": "<json de licencia firmada>" }` o
`{ "license": { ... } }`. La licencia se verifica localmente con Ed25519 con las
llaves publicas empaquetadas (este candidato incluye la oficial `prod-2026-10-26` y arranca en
`enforced`; `NEXO_LICENSE_ENFORCEMENT=0` activa `advisory`) o las configuradas por entorno; no hace llamadas de red, no habla con
checkout/billing y no desbloquea nada si la firma no valida. Sin licencia valida,
Nexo opera en Free. El runtime solo debe recibir llaves publicas; las llaves
privadas de firma pertenecen a la capa comercial/offline y no deben vivir en
`nexo/`, variables de entorno del runtime, builds distribuidos ni el repo.

`POST /license/clear` recibe `{ "confirmation_token": "CONFIRM-CLEAR-LICENSE" }`
y elimina solo el archivo de licencia local. El token evita limpieza accidental
desde una UI local.

`/graph-status`:

```json
{
  "graph_contract_name": "nexo.graph",
  "graph_contract_version": "0.1.0",
  "available": true,
  "ready": true,
  "backend": "DictGraphBackend",
  "node_count": 120,
  "edge_count": 240,
  "edges_by_kind": {"imports": 90},
  "truncated": false,
  "build_aborted": false,
  "building": false,
  "fallback": "BFS/risk_policy/retrieval_default"
}
```

`/graph/impact?paths=nexo/patcher.py` devuelve un objeto `impact` acotado con
rutas, ids dependientes, tests, nivel de riesgo y recomendacion. La superficie del
grafo usa el contrato `nexo.graph` version `0.1.0` y no debe incluir contenido de
archivos fuente. `nexo.graph` sigue la misma politica de versiones que
`nexo.local_http`: version semantica, campos nuevos aditivos y bump de version
cuando cambia el significado de un campo estable.

`/graph/subgraph?root=nexo/patcher.py&max_nodes=20` devuelve metadatos acotados de
`nodes` y `edges`. `max_nodes` queda limitado por el tope de exportacion del grafo.

`/dashboard/run-tree` devuelve un arbol jerarquico local del runtime: runtime ->
misiones -> MissionTodo/checkpoints/observaciones/eventos. Se deriva de jobs
persistidos, memoria de trabajo y trazas de ejecucion; es de solo lectura y
redacta los campos sensibles antes de exponerlos. `/dashboard/data` incluye la
misma forma bajo `run_tree` para clientes de UI.

`/plugins` devuelve el catalogo estatico de plugins locales. Lee los datos
literales de `MANIFEST` en `nexo_plugins/*.py` y las especificaciones de
`NEXO_COMMAND_PLUGINS` sin importar los modulos. Cada entrada expone estado
(`discovered_disabled`, `load_enabled`, `invalid`, `quarantined_by_allowlist`),
comandos, digest y metadatos de la frontera de confianza.

`GET /skills` devuelve el catalogo estatico de Skills declarativas de Nexo. Lee
`manifest.json` y `SKILL.md` sin importar ni ejecutar codigo externo. Cada entrada
expone id/version de la Skill, herramientas declaradas, modos permitidos, digest,
origen y frontera de confianza. La ejecucion de herramientas sigue gobernada por
el registro de herramientas, la politica de riesgo, las aprobaciones, la
redaccion y el registro de evidencia.

`GET /extras` devuelve el estado local de integridad de los bundles opcionales.
Ni el descubrimiento ni la instalacion importan o ejecutan su contenido; cualquier
uso de un adaptador sigue detras de la allowlist, las aprobaciones y los
contratos de evidencia existentes.

`GET /worktrees` devuelve una instantanea local y de solo lectura de
`git worktree list --porcelain`. El payload usa el schema `nexo.git_worktrees`,
incluye entradas `worktrees[]` con `path` redactado, `head`, `branch`,
`detached`, `bare` y `current`, mas un `summary` compacto. No crea, borra, hace
checkout ni muta worktrees.

`POST /worktrees` prepara o ejecuta mutaciones gobernadas de worktrees gestionados
con una **concesion por accion en dos pasos**. Paso 1: el cliente envia la accion
(`{"action":"create","branch":"feature/x","name":"feature-x","base_ref":"HEAD"}` o
`{"action":"remove","target":"feature-x"}`) sin concesion; el servidor recalcula el
plan (bajo `<repo>.worktrees/`, nunca `--force`) y responde `428` con schema
`nexo.git_worktree_mutation`, `approval_method:"per_action_grant"`, un
`approval_grant_id` no adivinable de un solo uso, `grant_expires_at` y el plan
redactado. Paso 2: el cliente reenvia la misma accion mas `approval_grant_id`; el
servidor canjea la concesion contra el plan recalculado exacto (falla si ya se
consumio, expiro o pertenece a otra accion) y solo entonces ejecuta mediante
`SafeShellRunner`, devolviendo stdout/stderr redactados y el codigo de salida.

**Modelo de seguridad del gate estricto HTTP (concesion por accion).**
`POST /worktrees` y `POST /tools/<name>/run` ya no aceptan un `confirmation_token`
constante compartido. Cada accion destructiva `confirm_strict` requiere una
concesion **no adivinable** (`secrets.token_urlsafe`), **de un solo uso** (se
consume al canjearla), **con TTL** (~5 min) y **ligada al digest exacto de la
accion** (tipo + argv / tool + args): una concesion emitida para
`remove feature-x` no puede ejecutar `remove feature-y` ni reutilizarse. El
almacen de concesiones es por servidor y en memoria (un reinicio invalida las
confirmaciones pendientes, que falla cerrado). Es asimetrico a proposito con el
flujo de dos pasos de la CLI (`/worktrees remove` y `/mission cleanup` devuelven
una accion pendiente que confirma una persona). La frontera de confianza completa
es: bind loopback (`127.0.0.1`) + autenticacion Bearer/`X-Nexo-Token` por sesion
aplicada antes del despacho (sin autenticar -> `401`) + la concesion por accion.
La Console web hace los dos pasos de forma transparente y usa el texto
`git worktree` tecleado solo como friccion de presencia humana en el cliente
(nunca se envia como aprobacion).

`POST /jobs` y `POST /missions` aceptan `worktree_name` o
`worktree: {"name": "..."}` opcionales. El valor se valida como nombre de worktree
gestionado, se persiste como `artifacts.worktree.name` y el ejecutor del runtime
lo resuelve despues bajo `<repo>.worktrees/`. Raices ausentes o no gestionadas
fallan cerrado durante la ejecucion. Cuando un job con worktree cierra como
`completed`, `failed` o `cancelled`, el runtime adjunta `artifacts.worktree_cleanup`
como view-model redactado de confirmacion pendiente (`SHELL_GIT_WRITE`,
`confirm_strict`, token `git worktree`, sin `--force`). `/dashboard/data` incluye
por mision los campos redactados `worktree`, `worktree_cleanup` y `checkpoints`;
`/dashboard` y `/console` los muestran. `/console` puede crear un worktree con
`POST /worktrees` antes de enviar una mision y ejecutar la limpieza por el mismo
endpoint gobernado con el flujo de concesion en dos pasos.

Las respuestas de `/jobs`, `/missions` y del detalle de mision no deben exponer
`pending_patch` en crudo (se reemplaza por `{"redacted": true}`). Las trazas de
ejecucion se truncan en las respuestas de lista. `/dashboard/data` incluye
`code_graph` con la misma forma saneada que `/graph-status`.

## Limites

- Cuerpo de POST: maximo 64 KB. Un cuerpo mayor se rechaza con `400`.
- `/context/capabilities.max_text_chars` queda por debajo del limite del cuerpo
  para que los clientes JSON no anuncien subidas imposibles.
- Campos de texto como `kind`, `objective` y `query` se truncan a 2048 caracteres.
- Las descargas de reportes se limitan a archivos de reporte conocidos dentro del
  directorio de reportes de la mision.
- Los campos `base_url` se redactan antes de exponerse.
- Rate limit: 200 peticiones por segundo, contadas antes de la autenticacion.

## Respuestas de error

- JSON invalido: `400 {"error": "JSON invalido"}`.
- Cabecera `Host` que no es localhost/loopback (defensa contra DNS rebinding):
  `400 {"error": "Host debe ser localhost/loopback"}`.
- Sin token o token incorrecto: `401`.
- Job, mision o conflicto inexistente: `404 {"error": "... no encontrado"}`.
- Ruta no soportada: `404 {"error": "not_found"}`.
- Metodo no soportado (`HEAD`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `GET /tick`): `405`.
- POST sin `Content-Type: application/json`: `415`.
- Concesion por accion requerida (`POST /worktrees`, tools estrictas): `428`.
- Exceso de peticiones: `429 {"error": "rate limit"}`.
- Runtime ocupado por otro hilo: `503` con `Retry-After: 2`.
- Denegacion de riesgo o aprobacion: la respuesta sigue siendo JSON e indica si
  hace falta aprobacion cuando aplica.

## Compatibilidad

Los clientes deben detectar capacidades mediante `/capabilities` y tolerar campos
aditivos. No deben depender de artefactos privados, trazas en crudo ni nombres de
archivos de reporte no listados.
