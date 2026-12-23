# Contrato MCP vs HTTP: procesos aislados

🌐 **Español** · [English](mcp-http-contract.en.md)

Estado: **decidido y vigente**. Validado por `tests/test_mcp_http_coexistence.py`.

## Decision

Para consumir servidores externos desde Nexo, consulta el [cliente MCP stdio](mcp-client.md).
El contrato de esta pagina describe el servidor de Nexo y su convivencia con HTTP.

Nexo expone dos superficies sobre un mismo estado conversacional persistente:

- **HTTP API** (`nexo/http_server.py` + `nexo/app_factory.py`): un daemon local
  que construye **su propio** engine/runtime y crea/avanza misiones (jobs).
- **MCP server** (`nexo/mcp_server.py`, `build_project_adapter`): un proceso stdio
  que construye **otro** engine independiente y expone tools, estado de conversacion
  y progreso. Puede iniciar sin proyecto, con `--working-directory`, o abrir un
  proyecto explicitamente mediante `--workspace`.

Se adopta la **Opcion B**: **instancias independientes** con un **contrato explicito**
de coordinacion por archivos, en lugar de un engine/registry compartido. No se construye
un engine compartido: dos engines sobre un mismo objeto en memoria acoplaria runtimes,
locks y jobs, justo el riesgo de "estados divergentes" que la auditoria senala.

## Que se comparte y que no

Cuando HTTP/CLI y MCP usan el mismo `--data-root` y `--conversation-id`, comparten el
directorio nativo de esa conversacion: alcance, job store, eventos, memoria,
configuracion, cursores y locks. **No** comparten estado en memoria: cada proceso
tiene su engine y su runtime. Los grants one-shot de nube no se persisten ni cruzan
procesos. Si los identificadores de conversacion son distintos, el aislamiento es
intencional y tampoco se comparten aprobaciones MCP.

## Primitivas de seguridad cross-process (ya existentes)

La coexistencia segura no depende de un mutex global unico, sino de primitivas
por-recurso, todas **fail-closed**:

1. **`WorkspaceLockManager`** (`nexo/workspace_locks.py`): lock cross-process por
   target sobre `workspace_locks.json`, con guarda OS en el sidecar `.lock`
   (`msvcrt.locking` en Windows / `fcntl.flock` en POSIX), *fencing tokens*
   (`lock_token` + `generation`) y *lease*/expiracion. Si no hay guarda OS disponible,
   las operaciones **mutantes** lanzan `WorkspaceLockStateError` (no degradan en
   silencio). `validate_write_access` exige un *fence* valido del propio job: un engine
   ajeno (otro `job_id`) es rechazado.
   Las mutaciones de archivos mantienen la misma guarda entre la comprobacion
   final del fence y el efecto en disco. Los comandos capaces de escribir reservan
   el workspace completo durante la ejecucion, renuevan su lease y cancelan el
   proceso si pierden esa reserva. Una aprobacion humana no sustituye el ownership.
2. **`JobStore._claim_guard`** (`nexo/runtime/storage.py`): `os.open(O_CREAT|O_EXCL)`
   sobre `.runtime_claim.lock` con PID + heartbeat y reclamo de locks rancios; serializa
   la seccion critica de runtime-lock entre procesos.
3. **Escrituras atomicas** (`nexo/storage.py` `atomic_write_json/_text`): temp file +
   `os.fsync` + `os.replace` + fsync del directorio padre. Garantiza que un lector nunca
   vea un archivo a medio escribir aunque HTTP y MCP escriban a la vez (last-writer-wins
   coherente, sin *torn writes*). Los snapshots de job se redactan en reposo.

## Limites documentados (honestos)

- **Una fuente omitida no concede confianza interna.** Los callers internos del
  registro deben declarar su fuente. HTTP, MCP y Desktop fijan la suya en el
  servidor; fuentes ausentes o desconocidas no pueden reclamar el job ni el fence
  de otra ejecucion mediante campos reservados.

- **El modelo MCP no puede autoaprobar acciones sensibles.** Una tool gated devuelve
  `approval_required`; el host humano lista, aprueba o deniega la solicitud fuera del
  canal del modelo. La aprobacion es temporal, de un solo uso y ligada al digest exacto
  de tool y argumentos. El cliente reintenta mediante el adapter host, nunca enviando
  campos reservados por `tools/call`. Para usar `/mcp approve` desde la CLI, ambos
  procesos deben apuntar al mismo `data-root` y `conversation-id` (por ejemplo,
  `cli-default`). El servidor MCP sigue desactivado por defecto (`--enable`).
- **Sin proyecto no significa sin aislamiento.** El cwd tecnico es el scratch privado
  de la conversacion; `--working-directory` anade una carpeta activa sin RAG y
  `--workspace` es la unica forma de abrirla como proyecto desde esta entrada.
- **HTTP serializa peticiones.** `HTTPServer` de un solo hilo + lock global del handler
  (decision deliberada; cambiarlo a `ThreadingHTTPServer` exigiria locks por-recurso).
- **No hay un mutex global de workspace unico.** La coordinacion es por-recurso (lock por
  target + claim guard por seccion de runtime). Es suficiente e intencional.
- **Sin escritura concurrente al mismo job desde dos engines a la vez de forma
  coordinada**: el ultimo `save` gana de forma atomica (archivo siempre valido); la
  exclusion logica de escrituras sobre el mismo *target de codigo* la da el
  `WorkspaceLockManager`, no el job store.

## Validacion

`tests/test_mcp_http_coexistence.py`:
- dos `JobStore` independientes sobre el mismo `jobs/` ven el mismo estado sin corrupcion;
- escrituras concurrentes al mismo job desde dos stores dejan el archivo en JSON valido;
- el `WorkspaceLockManager` impide que un segundo engine pise un target ya bloqueado
  (`conflict_pending`) y `validate_write_access` rechaza al engine sin *fence* valido.

`tests/test_workspace_locks_hardening.py` y `tests/test_job_store.py` cubren el
fail-closed de las primitivas subyacentes.
