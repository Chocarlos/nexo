# Configuracion de modelos y runtime multi-backend

🌐 **Español** · [English](model-configuration.en.md)

Nexo es local-first. Por defecto no envia contenido a cloud y mantiene a Ollama como experiencia simple por defecto, pero ahora soporta multiples runtimes de inferencia bajo contratos comunes.

## Backends soportados

- `ollama`
- `llamacpp`
- `openai_compatible`
- `openai_compatible_local`
- `lmstudio`
- `jan`
- `anthropic`

Los providers cloud compatibles siguen siendo:

- `openai`
- `openai_compatible`
- `openai_compatible_cloud`

OpenCode, Cursor, VS Code y Antigravity no son providers de modelo para
`models.yaml`. Esos clientes se conectan a Nexo por MCP stdio; la inferencia
sigue usando uno de los providers anteriores. Usa `integrations/editors/README.md`
para configurar clientes MCP.

## Archivos y precedencia

Orden de carga:

`models.yaml -> user_models.yaml -> variables de entorno -> overrides de sesion`

- `models.yaml`: defaults del proyecto o del paquete.
- `user_models.yaml`: preferencias locales del usuario; Nexo no lo sobreescribe al actualizar defaults.
- `.nexo_data/...`: benchmark, trazas y artefactos de aprendizaje.

Si `user_models.yaml` esta corrupto, Nexo conserva los defaults y reporta el error claramente.

`user_models.yaml` esta ignorado por Git y es el override oficial por maquina o
proyecto. Versiona valores seguros en `models.yaml` y deja en `user_models.yaml`
los backends locales concretos, rutas de modelos y toggles como
`local_cpp.enabled: true`. Nexo lo busca en la raiz del proyecto y en
`<data_dir>/config/user_models.yaml`. Ejemplo:

```yaml
model_selection:
  mode: manual
  default_backend: local_cpp

local_cpp:
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: performance
```

El loader valida el esquema al cargar: campos desconocidos, providers invalidos o
perfiles activos sin `model`/`model_id` fallan temprano con un error de
configuracion. Si `PyYAML` no esta disponible, un parser minimo lee el formato
plano (listas multilinea e inline, strings con comillas y comentarios inline
simples); si `models.yaml` usa estructuras anidadas no soportadas, el arranque
falla con un mensaje claro para instalar PyYAML.

El prompt caching es conservador: solo se hashea el prefijo `system` estable; el
contexto activo del turno no entra al hash.

## model_selection

`model_selection` define la politica global:

```yaml
model_selection:
  mode: auto
  default_backend: local_default
  allow_runtime_switching: true
  fallback_order:
    - local_fast
    - local_default
    - local_cpp
    - cloud_fallback
```

- `mode=auto`: Nexo elige el backend usando tipo de tarea, `reasoning_effort`, disponibilidad y benchmark.
- `mode=manual`: Nexo intenta usar el backend elegido por el usuario.
- `allow_runtime_switching=false`: en manual estricto no hay fallback silencioso.

## Perfiles canonicos

`models.yaml` suele declarar:

- `local_default`
- `local_fast`
- `local_cpp`
- `cloud_fallback`

Campos soportados por perfil:

- `provider`
- `model` o `model_id`
- `enabled`
- `base_url`
- `api_key_env`
- `max_context_tokens`
- `reserved_reasoning_tokens`
- `max_output_tokens`
- `prefer_cloud_for_tasks`
- `prompt_profile`
- `supports_prompt_caching`
- `prompt_cache_header`
- `performance_profile`
- `advanced`

## Contexto y timeout de Ollama

El cliente usa `advanced.num_ctx` del perfil, el `num_ctx` heredado dentro
de `advanced.options`, `max_context_tokens` del perfil o
`NEXO_OLLAMA_NUM_CTX`, en ese orden. Si ningún valor es positivo, Ollama
conserva su valor predeterminado. Cuando los metadatos recientes de
`/api/show` anuncian un límite inferior, Nexo lo aplica y registra el ajuste.
`OLLAMA_TIMEOUT_SECONDS` gobierna el tiempo de espera de la petición.
La huella del prefijo incluye el modelo, la plantilla conocida, las opciones,
el manifiesto y los permisos vigentes. Una huella repetida acredita identidad
de configuración. La reutilización de KV-cache requiere una medida del backend.

## llama.cpp

`llama.cpp` usa `base_url` y puede apoyarse en servidores OpenAI-compatible, por ejemplo:

```yaml
local_cpp:
  provider: llamacpp
  model: qwen2.5-coder-14b-instruct-q5_k_m.gguf
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: balanced
  advanced:
    temperature: 0.15
    top_p: 0.9
    top_k: 40
    repeat_penalty: 1.08
    seed: -1
    threads: auto
    batch_size: auto
    gpu_layers: auto
```

Perfiles disponibles:

- `low_resource`
- `balanced`
- `performance`
- `custom`

Nexo traduce esos perfiles a `batch_size`, `gpu_layers`, `threads` y presupuestos de contexto sin obligar al usuario a entender cada parametro.

## OpenAI-compatible

Cloud fallback o servidores externos compatibles deben declarar `base_url` y `api_key_env`.

```yaml
cloud_fallback:
  provider: openai_compatible
  model: gpt-4.1-mini
  enabled: true
  base_url: https://api.openai.com/v1
  api_key_env: OPENAI_API_KEY
```

No pegues secretos en YAML.

## Providers cloud con nombre nativo

Nexo acepta ademas estos nombres de provider directamente en `models.yaml`
(viajan internamente por el adaptador OpenAI-compatible; los presets se
aplican cuando no declaras `base_url`/`api_key_env` a mano):

| provider | base_url por defecto | api_key_env |
|---|---|---|
| `deepseek` | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` |
| `moonshot` | `https://api.moonshot.ai/v1` | `MOONSHOT_API_KEY` |
| `xai` | `https://api.x.ai/v1` | `XAI_API_KEY` |
| `qwen` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `minimax` | `https://api.minimax.io/v1` | `MINIMAX_API_KEY` |
| `zai` | `https://api.z.ai/api/paas/v4` | `ZAI_API_KEY` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |

```yaml
extra_profiles:
  - alias: deepseek_fast
    provider: deepseek
    model: deepseek-chat
```

Notas:

- Todos son providers cloud: requieren credencial (`require_api_key`) y el
  egress esta gated por la politica de cloud vigente
  (`allow_cloud_fallback`/`ask_before_cloud` + privacidad); sin aprobacion
  explicita, el egress queda bloqueado. La credencial se resuelve por variable
  de entorno o `/keys` con el nombre del env var.
- `advanced.json_mode`: `auto` (default) envia `response_format` y degrada
  limpio a instruccion de prompt si el endpoint lo rechaza; `on` lo exige;
  `off` nunca lo envia (solo instruccion). Algunos endpoints compatibles no
  soportan `response_format json_object`.
- El reporte de `usage` del endpoint (tokens reales) se usa cuando esta
  presente; si el endpoint no lo reporta, Nexo aproxima localmente.
- Smoke de verificacion: `python scripts/smoke_cloud_providers.py [--provider <name>]`
  valida gate de egress, inventario `/models` y chat de 1 turno (contra
  loopback fake sin credencial; contra el endpoint real si la env var existe).

## Inventario y selector por conversacion

`ModelInventoryService` combina perfiles configurados con descubrimiento local y
remoto. El selector expone `auto` y targets estables con ID `provider:model`.
Cada target declara `origin`, `scope`, `ready`, `blocker` y `capabilities`.

- Ollama usa `GET /api/tags` y `POST /api/show` para inventario y diagnostico.
  Mientras `OllamaProvider` use el wire legacy de texto, no publica `image`
  aunque `/api/show` anuncie vision.
- llama.cpp usa los perfiles configurados y su healthcheck local.
- endpoints OpenAI-compatible habilitados consultan `GET /models`.
- Un target Anthropic configurado publica las capacidades nativas estaticas
  `image`/`pdf` y puede seleccionarse sin contacto si cloud esta habilitado.
  `GET /v1/models` solo se consulta con credencial y politica de contacto; esa
  verificacion remota es autoritativa cuando incluye `capabilities`: puede
  revocar image/PDF para el modelo concreto y solo agrega features declaradas
  como Files, esfuerzo o structured outputs.
- la cache es thread-safe, tiene TTL e invalidacion explicita; un reload de
  configuracion debe llamar `inventory.invalidate()`.

Documentacion primaria: [Ollama list models](https://docs.ollama.com/api/tags),
[Ollama show](https://docs.ollama.com/api-reference/show-model-details) y
[Ollama vision](https://docs.ollama.com/capabilities/vision).

`ConversationModelSettingsService` valida, sin persistir, estos campos de un
`ConversationScope` schema v2:

- `model_target_id`: `auto` o un target presente en el inventario.
- `reasoning_effort`: `none`, `low`, `medium`, `high` o `xhigh`.

`begin_turn(scope)` congela el snapshot del turno. `change(...,
turn_in_progress=True)` indica `applies_next_turn=True`; el catalogo de
conversaciones persiste el resultado. Un target manual es primario. Si
`allow_runtime_switching=true`, su plan solo contiene fallbacks locales y cada
cambio requiere aviso/evidencia. El plan nunca agrega cloud silenciosamente.
El runtime no pasa un binding para `auto`; para un target manual pasa el
`ModelTargetBinding` resuelto a `ModelCaller.call_model`, junto con su
`profile_alias`, para que el model exacto seleccionado llegue al payload.

## Anthropic

Ejemplo de perfil:

```yaml
cloud_fallback:
  provider: anthropic
  model: <model-id-from-v1-models>
  enabled: true
  base_url: https://api.anthropic.com
  api_key_env: ANTHROPIC_API_KEY
```

La variable `ANTHROPIC_API_KEY` tiene precedencia sobre el CredentialStore. La
clave no se escribe en YAML, diagnosticos, errores ni actividades. Consulta
[`anthropic-provider.md`](anthropic-provider.md) para Messages, streaming,
imagen/PDF, Files, aprobacion y retencion.

Configurar un perfil cloud no autoriza egress por si solo. Para mantener el
contrato local-first, Nexo tambien evalua la politica de privacidad del runtime:

- `NEXO_MODEL_PRIVACY_MODE=local_first` mantiene el comportamiento local-first.
- `NEXO_ALLOW_CLOUD_FALLBACK=1` habilita capacidad de egress cloud tras una
  decision explicita del operador.
- `NEXO_ASK_BEFORE_CLOUD=1` fuerza aprobacion humana antes de enviar contexto a
  un backend cloud.

## Prompt estatico y cache de prompts

Cada turno se arma como `[prompt estatico][historial][resumen][contexto activo][guia del turno][mensaje]`
(layout `tail`, el default). El prompt estatico (base, proyecto, seguridad e instrucciones del proyecto)
no cambia entre turnos; lo que si cambia (modo, guia segun el input y el esfuerzo, skills, contexto
recuperado y resumen rodante) va despues del historial. Asi el prefijo `[estatico + historial]` solo crece,
su hash (`prompt_prefix_hash`) es estable y los backends pueden reutilizarlo:

- **Local (Ollama, llama.cpp)**: reutilizan la KV-cache del prefijo comun. Nexo envia
  `keep_alive` (`NEXO_OLLAMA_KEEP_ALIVE`, `10m` por defecto; `advanced.keep_alive` del perfil tiene
  prioridad) para que el modelo no se descargue entre turnos.
- **OpenAI-compatible**: cache por prefijo automatica en los que la ofrecen; con
  `supports_prompt_caching: true` y `prompt_cache_header` se envia ademas el hash estable.
- **Anthropic**: con `supports_prompt_caching: true` en el perfil se marcan dos puntos de corte
  `cache_control` efimeros (fin del system estatico y fin del historial). La API solo admite `system` al
  inicio, asi que el contexto del turno viaja dentro del ultimo mensaje user. La cache solo aplica por
  encima del minimo de tokens del modelo y cobra la escritura: es opt-in. `cache_read_input_tokens` en el
  uso confirma los aciertos.

Si tu backend rechaza mensajes `system` despues del primero (plantillas de chat estrictas), usa
`NEXO_PROMPT_LAYOUT=head` para volver al layout anterior.

## Variables de entorno utiles

```powershell
$env:NEXO_MODEL_SELECTION_MODE = "manual"
$env:NEXO_DEFAULT_BACKEND = "local_cpp"
$env:NEXO_ALLOW_RUNTIME_SWITCHING = "1"
$env:NEXO_FALLBACK_ORDER = "local_cpp,local_default,cloud_fallback"
$env:NEXO_MODEL_PRIVACY_MODE = "local_first"
$env:NEXO_ALLOW_CLOUD_FALLBACK = "0"
$env:NEXO_ASK_BEFORE_CLOUD = "1"
$env:NEXO_LOCAL_CPP_BASE_URL = "http://127.0.0.1:8080"
$env:NEXO_LOCAL_CPP_MODEL = "qwen2.5-coder-14b-instruct-q5_k_m.gguf"
```

## CLI y API local

Desde CLI:

- `/model`
- `/model status`
- `/model doctor`
- `/model set mode auto`
- `/model set mode manual`
- `/model set backend local_cpp`
- `/model set profile balanced`
- `/model advanced local_cpp temperature 0.1`
- `/model benchmark`

Desde API local:

- `GET /models`
- `GET /models/status`
- `GET /models/providers`
- `GET /models/selection`
- `POST /models/selection`
- `POST /models/benchmark`
- `POST /models/provider/<alias>/test`

## Seguridad y fallback

- `mode=manual` y `allow_runtime_switching=false`: no hay fallback silencioso.
- `mode=manual` y `allow_runtime_switching=true`: se permite fallback, pero queda registrado.
- `mode=auto`: se puede cambiar de backend segun policy, health y benchmark.
- Un perfil `cloud_fallback` configurado sigue bloqueado si
  `NEXO_ALLOW_CLOUD_FALLBACK` no esta habilitado. Con
  `NEXO_ASK_BEFORE_CLOUD=1` es seleccionable sin contacto; la aprobacion se
  exige al ejecutar el turno, antes de cualquier egreso.
- secretos, endpoints con credenciales y tokens se redaccionan en status, dashboard, API y trazas.
