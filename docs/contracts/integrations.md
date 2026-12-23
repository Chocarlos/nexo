# Contratos de integracion

🌐 **Español** · [English](integrations.en.md)

Esta pagina congela el contrato local pre-beta para VS Code, MCP, approvals, web tools y observabilidad. La fuente de verdad programatica vive en `nexo.integrations_contract`.

## VS Code

- Version: igual a `nexo.local_http` (`0.2.0`, ver `nexo.http_contracts.HTTP_CONTRACT_VERSION`).
- Transporte: HTTP local en `127.0.0.1`.
- El cliente no embebe Nexo y no debe proxyear el servidor a red externa.
- Endpoints primarios: `/health`, `/capabilities`, `/diagnostics`, `/missions/<id>/timeline`, `/missions/<id>/report`, `/tools/<tool>/run`, `/workspace/open`, `/dashboard/observability`.
- Cambios compatibles: campos nuevos y endpoints nuevos.
- Cambios incompatibles: renombrar campos existentes, cambiar semantica de approval o relajar redaccion.

## Adaptador MCP

- Estado por defecto: deshabilitado.
- Transportes actuales: in-process y stdio; no abre listener de red.
- Entrypoint stdio seguro, persistente y sin proyecto por defecto: `python -m nexo.mcp_server`.
- Para publicar tools MCP se requiere opt-in explicito: `python -m nexo.mcp_server --enable`.
- `--working-directory <ruta>` anade una carpeta sin RAG; `--workspace <ruta>` la abre
  explicitamente como proyecto (por ejemplo `python -m nexo.mcp_server --workspace . --enable`).
- El descubrimiento de tools devuelve una lista vacia cuando esta deshabilitado.
- Estados de resultado estables: `ok`, `blocked`, `disabled`, `unknown`, `error`.
- Todas las tools pasan por `AgentToolRegistry` y `risk_policy`.
- Las tools con escritura requieren aprobacion; `approved=true` no evita policy ni safety. Por HTTP, las tools `confirm_strict` exigen ademas un `approval_grant_id` de un solo uso (ver `local-http.md`).
- Los errores y artifacts persistibles se redaccionan antes de exponerse; las lecturas
  locales autorizadas entregan el contenido efimero exacto.
- Recursos MCP estables: `nexo://status`, `nexo://tools`, `nexo://conversation`, `nexo://contract`.
- Prompts MCP estables: `nexo_status`, `nexo_safe_tool_use`.

## Clientes MCP de editores

- OpenCode, Cursor, VS Code y Antigravity son clientes MCP/editor, no providers de modelo.
- Configuracion programatica: `nexo.editor_integrations`.
- Contrato programatico: `nexo.integrations_contract.editor_mcp_contract()`.
- OpenCode usa `mcp.nexo.type = "local"` y comando array.
- VS Code usa `.vscode/mcp.json` con `servers.nexo.type = "stdio"`.
- Cursor usa `.cursor/mcp.json` con `mcpServers.nexo`.
- Antigravity usa la misma forma MCP stdio compatible salvo que su cliente local exija otra ruta.
- Los providers de inferencia siguen siendo Ollama, llama.cpp, servidores locales OpenAI-compatible, Anthropic nativo y providers cloud compatibles aprobados.

## Aprobaciones

Estados relevantes:

- `awaiting_approval`: la mision/job espera approval del operador.
- `awaiting_user_decision`: la mision necesita una decision explicita, por ejemplo conflictos.
- `blocked`: no puede continuar sin correccion o decision externa.
- `running`: puede avanzar.

Semantica:

- Approval normal confirma intencion para side effects permitidos por policy.
- Approval estricto requiere token exacto para acciones sensibles.
- Acciones sensibles como delete/move, escrituras de credenciales, workflows o comandos git mutantes no se autoaprueban en los modos Preguntar antes y Aceptar ediciones. El modo Automatico puede omitir esas aprobaciones ordinarias; siguen aplicandose los controles obligatorios de seguridad y politica.
- Acciones de bajo riesgo en modo autonomo pueden autoaprobarse solo si policy lo permite: lectura, listado, busqueda, inventario, tests y previews.

## Web tools

- Default: red apagada por conversación (`/web off`); además, red bajo policy, normalmente `ask` o `blocked`.
- Permiso por conversación: `/web off|docs|todo`. `docs` = `docs_fetch` + `package_metadata_lookup`; `todo` añade
  `web_fetch` y `web_search`. Equivale a la aprobación que `NetworkPolicy` exige; sin permiso la tool no se
  anuncia al modelo y responde `network_access_off`.
- Las cuatro tools son `READ_ONLY` e internas (`http_exposed=false`): no aparecen en HTTP ni en MCP.
- `web_search` usa un buscador configurado (`web_search_backend`: `none`, `searxng` con `web_search_url`, o `brave`
  con la clave `BRAVE_SEARCH_API_KEY`); nunca abre la consulta como URL. Sin buscador responde que no hay uno.
- El contenido llega como texto limpio (HTML sin scripts ni texto oculto), acotado a 8000 caracteres, y envuelto
  como contenido no confiable (delimitadores con nonce, marcas de posible inyección).
- Tras contenido web en un turno, `run_command`, `delete_path`, `move_path` y similares no se ejecutan en ese turno
  (`NEXO_WEB_TAINT_GUARD`).
- `privacy_strict` bloquea todo sin excepciones.
- `docs_fetch`, `package_metadata` y fetches arbitrarios requieren decision de `NetworkPolicy` y approval cuando aplica.
- Los fetches ejecutados se registran en `web_audit.jsonl`.
- Las respuestas se redaccionan antes de persistirse o exponerse.
- Todo fetch ejecutado devuelve `citations`; `docs_fetch` requiere URL citable.
- Red real esta off por defecto; se habilita con un fetcher inyectado, con el permiso `/web` de la conversacion
  o, forzado para pruebas, con `NEXO_ENABLE_REAL_WEB_FETCH=1`. El fetcher real solo alcanza Internet publica.
- Estados de resultado estables: `ok`, `blocked`, `needs_approval`, `error`.

## Aislamiento de ejecucion

- Fuente de verdad: `ExecutionIsolation.to_dict()`.
- Providers: `none`, `wsl2`, `container`; `vm` esta reservado.
- `is_real=true` exige filesystem y red aislados.
- `can_execute_untrusted=true` exige provider disponible + aislamiento real.
- WSL2 con bubblewrap y bubblewrap nativo tambien pueden aislar la ejecucion cuando la
  sonda valida namespaces funcionales; sin esa sonda WSL2 solo informa estado y no ejecuta
  `untrusted_repo`.
- Docker/Podman/container, WSL2 con bubblewrap y bubblewrap nativo envuelven comandos para
  ejecucion no confiable cuando su wrapper esta listo.
- Docker/Podman no hacen pull automatico; la imagen debe existir localmente.
- Contenedor real ejecuta con `--network none`, HOME/TMP/cache efimeros y
  workspace montado bajo `/workspace`.
- Si `NEXO_RISK_PROFILE=untrusted_repo` y no hay provider real, tests/scripts del
  repo no se auto-ejecutan.

## Conector GitHub

- `CloudGitHubProvider` esta disabled por defecto.
- Lectura remota requiere approval y produce `ContextItem` externo redactado.
- Creacion de PR remoto crea draft PR via API, requiere approval, token y repo
  `owner/repo`.
- El conector GitHub no ejecuta git local. `git push`, `git commit`, `git merge`
  y equivalentes siguen siendo comandos shell gobernados por `SafeShellRunner`.

## Dashboard, diagnosticos y eventos

- Dashboard HTML es local, escapa HTML y no ejecuta acciones peligrosas por si mismo.
- `/dashboard/data` es el ViewModel JSON para UI local.
- `/dashboard/observability` resume locks, conflictos y auditoria web.
- `/dashboard/run-tree` expone el arbol runtime -> misiones -> MissionTodo/checkpoints/observations/events, read-only y redaccionado.
- `/plugins` expone discovery local estatico de manifests sin ejecutar codigo de plugins.
- `/worktrees` expone discovery local read-only de `git worktree list --porcelain`; no crea, borra ni cambia ramas/worktrees.
- `/diagnostics` devuelve estado de LSP/tests/validacion/patches cuando existe informacion.
- `/events` usa cursor simple con `since_id`; consumidores deben tolerar eventos desconocidos.

## Jobs y misiones

Estados principales estables:

- `queued`
- `planning`
- `awaiting_approval`
- `running`
- `validating`
- `repairing`
- `blocked`
- `failed`
- `completed`
- `cancelled`

Los artifacts expuestos por HTTP son sanitizados. `pending_patch`, contenido completo de archivos, raw LLM responses y trazas largas no forman parte del contrato publico.
