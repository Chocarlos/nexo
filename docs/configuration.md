# Configuración y variables de entorno

🌐 **Español** · [English](configuration.en.md)

Referencia técnica de todo lo que se puede ajustar sin tocar código. Para empezar
no necesitas nada de esto: los valores por defecto son seguros y local-first.

## Archivos de configuración

| Archivo | Para qué sirve | Dónde vive |
|---|---|---|
| `models.yaml` | Perfiles de modelo versionados con valores seguros por defecto | Raíz del proyecto (o `NEXO_MODELS_FILE`) |
| `user_models.yaml` | Preferencias de modelo por máquina o proyecto (ignorado por Git) | Raíz del proyecto y `<data_dir>/config/` |
| `user_config.json` | Preferencias de usuario, como el `reasoning_effort` por defecto | `%APPDATA%\Nexo\` en Windows, `~/.config/nexo/` en el resto (o `NEXO_USER_CONFIG`) |
| `risk_policy.default.yaml` | Política de riesgo por defecto | Raíz del repo / paquete `nexo/defaults/` |
| `NEXO.md` | Instrucciones de proyecto legibles por personas (`nexo init` crea una base) | Raíz del proyecto |

Precedencia de la configuración de modelos:

`models.yaml` → `user_models.yaml` → variables de entorno → cambios de la sesión

La guía completa de modelos está en [model-configuration.md](model-configuration.md).

## Dónde guarda Nexo sus datos

- **Por proyecto:** `.nexo_data/<project-id>/` dentro del proyecto (historial,
  índice, misiones, jobs, reportes, trazas). Si el proyecto ya tenía
  `.chatbot_data/`, Nexo la sigue usando y no crea `.nexo_data/` a su lado;
  `nexo doctor` explica cómo migrar a mano. Se puede cambiar con `NEXO_DATA_DIR`.
- **Datos nativos (conversaciones, adjuntos, scratch):**
  `%LOCALAPPDATA%\Nexo` en Windows, `~/Library/Application Support/Nexo` en macOS
  y `$XDG_DATA_HOME/nexo` (o `~/.local/share/nexo`) en Linux. Se puede cambiar con
  `NEXO_DATA_HOME`.
- **Licencia local:** `%LOCALAPPDATA%\Nexo\license.json` en Windows o
  `$XDG_CONFIG_HOME/nexo/license.json` en el resto (o `NEXO_LICENSE_FILE`).

El detalle de cada archivo está en [architecture.md](architecture.md#persistencia-y-trazabilidad).

## Nombres heredados

Cada variable `NEXO_WORKSPACE`, `NEXO_DATA_DIR`, `NEXO_MODELS_FILE`,
`NEXO_COMMAND_PLUGINS` y `NEXO_ENABLE_WORKSPACE_PLUGINS` acepta también su nombre
anterior `CHATBOT_*`. Si existen las dos, gana `NEXO_*`. Los plugins de workspace
se buscan en `nexo_plugins/` y, si no existe, en `chatbot_plugins/`.

## Proyecto y datos

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_WORKSPACE` | carpeta actual | Proyecto activo al arrancar |
| `NEXO_DATA_DIR` | `.nexo_data/` del proyecto | Carpeta de memoria, índice y logs |
| `NEXO_DATA_HOME` | ver arriba | Raíz de datos nativos (conversaciones, adjuntos) |
| `NEXO_MODELS_FILE` | `models.yaml` | Ruta del archivo de perfiles de modelo |
| `NEXO_USER_CONFIG` | ver arriba | Ruta de `user_config.json` |
| `BOT_NAME` | `Nexo` | Nombre que usa el asistente |
| `SYSTEM_PROMPT` | prompt base | Sustituye el system prompt base |

## Modelos e inferencia

| Variable | Por defecto | Efecto |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Endpoint de Ollama |
| `OLLAMA_MODEL` | `llama3` | Modelo de Ollama por defecto |
| `OLLAMA_TIMEOUT_SECONDS` | `120` | Timeout de inferencia |
| `NEXO_MODEL_SELECTION_MODE` | según `models.yaml` | `auto` o `manual` |
| `NEXO_DEFAULT_BACKEND` | según `models.yaml` | Backend por defecto (por ejemplo `local_cpp`) |
| `NEXO_ALLOW_RUNTIME_SWITCHING` | según `models.yaml` | Permite cambiar de modelo durante el turno |
| `NEXO_FALLBACK_ORDER` | según `models.yaml` | Orden de fallback separado por comas |
| `NEXO_LOCAL_CPP_BASE_URL` / `NEXO_LOCAL_CPP_MODEL` | — | Endpoint y modelo de llama.cpp |

Las credenciales cloud se leen de la variable que indica `api_key_env` en cada
perfil (por ejemplo `OPENAI_API_KEY`) o del almacén seguro (`/keys`). Nunca se
escriben en YAML.

## Privacidad, cloud y red

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_MODEL_PRIVACY_MODE` | `local_first` | Controla el envío a la nube; `privacy_strict` lo bloquea todo |
| `NEXO_ALLOW_CLOUD_FALLBACK` | `0` | `1` permite usar `cloud_fallback` |
| `NEXO_ASK_BEFORE_CLOUD` | `1` | Pide confirmación antes de cada envío a la nube |
| `NEXO_ENABLE_REAL_WEB_FETCH` | `0` | `1` fuerza el fetch HTTP real (pensado para pruebas); en uso normal la red la habilita `/web` por conversación. Siempre sujeto a política, citas y auditoría |
| `NEXO_WEB_SEARCH_BACKEND` | `none` | Buscador de `web_search`: `none`, `searxng` (con `NEXO_WEB_SEARCH_URL`) o `brave` (clave `BRAVE_SEARCH_API_KEY` en el entorno o con `/keys set`) |
| `NEXO_WEB_SEARCH_URL` | — | URL base de tu instancia de SearXNG (`search.formats` debe incluir `json`) |
| `NEXO_WEB_TAINT_GUARD` | `1` | `0` desactiva la guarda: tras contenido web en un turno, comandos, borrados y movimientos no se ejecutan en ese turno |
| `NEXO_WEB_MAX_CHARS` | `200000` | Tope de caracteres del contenido web recuperado |
| `NEXO_WEB_TIMEOUT_SECONDS` | `20` | Timeout del fetch web real |
| `NEXO_GITHUB_TOKEN` / `GITHUB_TOKEN` | — | Token del conector GitHub opt-in |
| `NEXO_GITHUB_REPOSITORY` / `GITHUB_REPOSITORY` | — | Repositorio `owner/repo` para la API de GitHub |
| `NEXO_PROMPT_LAYOUT` | `tail` | `tail`: prompt estático + historial + contexto y guía del turno al final (prefijo cacheable). `head`: layout anterior, para backends cuya plantilla de chat no admite mensajes `system` tardíos; ver [model-configuration.md](model-configuration.md) |
| `NEXO_OLLAMA_KEEP_ALIVE` | `10m` | `keep_alive` que se envía a Ollama si el perfil no define `advanced.keep_alive` (el de Ollama es 5 min); vacío o `default` deja el valor del servidor |
| `NEXO_DIAGNOSTICS_ENABLED` | `0` | Export local opt-in de diagnósticos técnicos; ver [diagnostics-telemetry.md](diagnostics-telemetry.md) |

Definir `GITHUB_TOKEN`/`GITHUB_REPOSITORY` no ejecuta git por sí solo: `git push`,
`commit` y `merge` siguen pasando por `SafeShellRunner` y confirmación estricta.

## Seguridad, permisos y ejecución

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_RISK_PROFILE` | política por defecto | Perfil de riesgo; usa `untrusted_repo` para repos de terceros |
| `NEXO_SANDBOX_PROVIDER` | `auto` | `none`, `wsl2`, `bwrap` (Linux), `container`, `docker`, `podman` o `vm` (reservado) |
| `NEXO_SANDBOX_MODE` | `untrusted_only` | `untrusted_only`: aísla repos con perfil `untrusted_repo`; `auto`: usa un tier real si está disponible (sin él, los repos de confianza corren en el host); `strict`: sin tier real exige aprobación en cualquier repo |
| `NEXO_SANDBOX_SESSION` | `oneshot` | `oneshot`: un contenedor por comando; `persistent`: reutiliza un contenedor de sesión por raíz de workspace |
| `NEXO_SANDBOX_HOST_ON_APPROVAL` | `0` | `1` ejecuta en el host lo aprobado explícitamente, sin el aislamiento de ejecución |
| `NEXO_SANDBOX_IMAGE` | `python:3.12-slim` | Imagen local del contenedor; Nexo no hace `pull` |
| `NEXO_BRIDGE_WARM_ISOLATION` | `1` | `0` impide que el sidecar de Desktop detecte el tier de aislamiento en segundo plano al crear cada motor (con WSL2 despierta la distro). El tier se detecta entonces al primer uso: un repo no confiable, los modos `auto` y `strict`, Diagnóstico o el doctor |
| `NEXO_WSL2_NET_ISOLATED` | — | Retirada, sin efecto. WSL2 solo cuenta como aislamiento cuando bubblewrap supera la sonda de namespaces |
| `NEXO_APPROVAL_GRANT_TTL_SECONDS` | `3600` | Vida de las concesiones de aprobación persistidas |
| `NEXO_PATCH_SNAPSHOTS` | `0` | `1` guarda pre-imágenes locales que permiten restaurar un patch tras reiniciar |
| `NEXO_SKILL_TOOL_ENFORCEMENT` | `audit` | `audit` registra herramientas fuera de lo declarado por una Skill; `off` lo desactiva |
| `COMMAND_TIMEOUT_SECONDS` | `20` | Timeout de los comandos de shell |

Con `strict` o el perfil `untrusted_repo`, un hook aprobado se bloquea si
su copia verificada carece de aislamiento de red comprobado. El resultado
`hook_network_isolation_required` aparece en el registro de hooks.

Las reglas completas están en [security-model.md](security-model.md).

## Credenciales y licencia

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_CREDENTIALS_FILE` | — | Apunta el almacén de credenciales a otra ruta (tests y tooling) |
| `NEXO_ALLOW_FILE_CREDENTIALS` | `0` | `1` acepta el almacén en archivo (base64 **reversible**, no cifrado) cuando no hay DPAPI ni keyring |
| `NEXO_DISABLE_KEYRING` | — | `1` no usa el keyring del sistema |
| `NEXO_LICENSE_FILE` | ver arriba | Ruta del archivo de licencia local |
| `NEXO_LICENSE_PUBLIC_KEYS` | — | JSON `{"key_id": "base64url_public_key"}` para verificar licencias Ed25519 |
| `NEXO_LICENSE_PUBLIC_KEYS_FILE` | — | Ruta a un JSON de llaves públicas |
| `NEXO_LICENSE_PUBLIC_KEY` / `NEXO_LICENSE_KEY_ID` | — | Alternativa para una sola llave pública |
| `NEXO_LICENSE_ENFORCEMENT` | según la llave empaquetada | `1` fuerza `enforced` y `0` fuerza `advisory` (los límites no bloquean). Sin la variable, es `enforced` si la compilación incluye una llave pública de licencias |

Las llaves **privadas** de licencia no tienen variable de runtime: viven en la capa
de emisión, fuera del repo y de los builds.

## Plugins

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_COMMAND_PLUGINS` | — | Plugins adicionales `modulo:Clase` separados por comas |
| `NEXO_ENABLE_WORKSPACE_PLUGINS` | `0` | `1` escanea `nexo_plugins/` del workspace |
| `NEXO_PLUGIN_ALLOWLIST` | — | Digests `sha256` permitidos (`digest` o `nombre:digest`) |

Ver [plugins.md](plugins.md).

## Contexto, memoria y presupuesto del prompt

| Variable | Por defecto | Efecto |
|---|---|---|
| `MAX_HISTORY_MESSAGES` | `10` | Mensajes de historial que entran al prompt |
| `SUMMARY_MAX_CHARS` | `2500` | Tamaño del resumen de conversación |
| `MAX_FILE_READ_CHARS` | `6000` | Caracteres por lectura de archivo |
| `MAX_COMMAND_OUTPUT_CHARS` | `4000` | Caracteres de salida de comandos |
| `MAX_CONTEXT_TOKENS` | `7000` | Tokens de contexto recuperado |
| `MAX_TOTAL_PROMPT_TOKENS` | `7800` | Tope total del prompt |
| `MAX_CONTEXT_CHUNKS` | `6` | Fragmentos de código por turno |
| `MAX_CONTEXT_CHARS` | `14000` | Caracteres de contexto por turno |
| `MAX_INDEX_FILE_CHARS` | `18000` | Caracteres indexados por archivo |
| `NEXO_TURN_OPERATIONAL_MEMORY` | `1` | `0` impide que el chat alimente la memoria operativa (fallos de pruebas tras una escritura y su arreglo); las misiones no se ven afectadas |
| `MAX_SCAN_DEPTH` | `8` | Profundidad máxima del escaneo de carpetas |
| `NEXO_MAX_INDEX_FILES` | `5000` | Tope de archivos indexados; `0` lo desactiva |
| `MAX_SELF_REVISION_ATTEMPTS` | `2` | Auto-revisiones de una respuesta |
| `DEEP_ANALYSIS_TIMEOUT_SECONDS` | `6` | Timeout del análisis profundo |
| `REFLECTION_INTERVAL_TURNS` | `5` | Cada cuántos turnos se reflexiona |
| `DREAM_INTERVAL_TURNS` | `10` | Cada cuántos turnos consolida memoria el ciclo Dream |
| `DREAM_INTERVAL_SECONDS` | `14400` | Intervalo del ciclo Dream (4 h) |
| `DREAM_MIN_TURNS_BEFORE_IDLE` | `3` | Turnos mínimos antes de consolidar en reposo |

## Embeddings

| Variable | Por defecto | Efecto |
|---|---|---|
| `EMBEDDINGS_ENABLED` | `1` | `0` desactiva los embeddings |
| `EMBEDDING_MODEL_NAME` | `sentence-transformers/all-MiniLM-L6-v2` | Modelo de embeddings |
| `EMBEDDING_ALLOW_DOWNLOAD` | `0` | `1` permite descargar el modelo; sin caché ni este flag se usa el backend hash offline |
| `MAX_EMBEDDING_CHARS` | `2400` | Caracteres por embedding |

## Grafo de código

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_GRAPH_ENABLED` | `1` | `0` vuelve al flujo sin grafo |
| `NEXO_GRAPH_BACKEND` | `networkx` | Cae a `dict` si networkx no está |
| `NEXO_GRAPH_AUTOBUILD` | `1` | Construye el grafo automáticamente |
| `NEXO_GRAPH_TS_ENABLED` | `1` | Indexa TypeScript/JavaScript si `tree-sitter` está instalado (`pip install -e ".[graph-ts]"`); `0` lo apaga. Sin el extra el grafo es solo Python |
| `NEXO_GRAPH_BUILD_TIMEOUT_SECONDS` | `20` | Tope del build del grafo |
| `NEXO_GRAPH_MAX_NODES` | `50000` | Tope duro de nodos |
| `NEXO_GRAPH_IMPACT_RISK_THRESHOLD` | `0.6` | Umbral de riesgo estructural |
| `NEXO_GRAPH_IMPACT_CRITICAL_DEPENDENTS` | `10` | Dependientes que elevan el impacto a crítico |
| `NEXO_GRAPH_SUBGRAPH_EXPORT_CAP` | `50` | Nodos máximos exportados por subgrafo |
| `NEXO_GRAPHRAG_ENABLED` | `0` | GraphRAG es opt-in |
| `NEXO_GRAPHRAG_SUMMARIZE_IN_DREAM` | `1` | Los resúmenes del grafo se generan solo en Dream |

El grafo es un índice derivado: si está deshabilitado, vacío o falla, Nexo vuelve
al comportamiento anterior sin bloquear el arranque ni el turno.

## Adjuntos (opcional)

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_ATTACHMENT_LOCAL_SEMANTICS` | apagado | Análisis semántico local de adjuntos (visión, OCR, audio) con un modelo de Ollama; puede tardar y desalojar al modelo de chat |
| `NEXO_TRANSCRIPTION_MODEL_DIR` | — | Carpeta local del modelo de transcripción |

## Servidor HTTP, actualizaciones y salida

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_HTTP_TOKEN` | token efímero | Token estable de la API HTTP local; sin él se imprime uno de sesión al arrancar |
| `NEXO_EXPERIMENTAL_UNSIGNED_UPDATES` | `0` | Junto a `--allow-unsigned`, permite paquetes de actualización sin firma del canal experimental |
| `NEXO_NO_ANSI` / `NO_COLOR` | — | Desactivan los colores ANSI del CLI |

## Desktop

| Variable | Por defecto | Efecto |
|---|---|---|
| `NEXO_PYTHON` | `.venv` del repo o `python` | Intérprete que usa el Desktop en desarrollo para lanzar el sidecar |
| `NEXO_BRIDGE_MISSION_CONDUCTOR` | `off` en el sidecar de Desktop, `on` en la terminal | `on` avanza las misiones del proyecto en segundo plano; `off` lo apaga también en la terminal |
| `NEXO_DESKTOP_RELEASE_DEV_DIR` | `desktop/release-dev/` | Salida de los paquetes de QA |

Las variables de firma del Desktop (`NEXO_WIN_CERT_*`, `WIN_CSC_*`) están en
[`desktop/README.md`](../desktop/README.md#release-firmado-de-windows).
