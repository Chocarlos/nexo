# Modelos

🌐 **Español** · [English](models.en.md)

Nexo no trae un modelo propio: usa el que tú elijas. Por defecto busca uno local
con Ollama, y puede usar también llama.cpp, servidores compatibles con OpenAI o
Anthropic. Lo cloud siempre es opt-in.

## Qué backend usar

| Backend | Cuándo |
|---|---|
| **Ollama** | La opción más simple y la recomendada para empezar |
| **llama.cpp** | Hardware limitado o ajuste fino (`threads`, `batch_size`, `gpu_layers`) |
| **OpenAI-compatible** | Servidores locales compatibles o un proveedor cloud |
| **Anthropic** | Proveedor cloud nativo, con adjuntos multimodales y aprobación de envío |

Estos adaptadores están implementados. La evidencia de proveedor real disponible
se limita a pruebas acotadas con Ollama, sin acreditar el flujo completo de Nexo.
La aceptación real de llama.cpp y de los proveedores cloud no está acreditada;
los smokes cloud siguen pendientes de Carlos (`pending-Carlos`).

## Nivel 1: listo para usar

1. Instala [Ollama](https://ollama.com) y déjalo en marcha.
2. Descarga los modelos de la configuración por defecto:

   ```powershell
   ollama pull llama3
   ollama pull deepseek-coder-v2:16b
   ```

3. Ejecuta `nexo run`. Con `nexo doctor` compruebas que los ves como `OK`.

La configuración por defecto (`models.yaml`) trae dos perfiles de Ollama
(`local_fast` con `llama3:latest` y `local_default` con
`deepseek-coder-v2:16b`), uno de llama.cpp desactivado y un `cloud_fallback`
bloqueado hasta que lo permitas.

## Nivel 2: elegir backend y modelo

- `nexo --setup-model` (solo, sin otras opciones) abre un asistente interactivo.
- En una conversación:

  ```text
  /model                         estado de los modelos
  /model set backend local_cpp   cambiar de backend
  /model set mode auto           selección automática o manual
  /model doctor                  diagnóstico de los backends
  ```

- En el Desktop, eliges el modelo debajo del compositor y gestionas proveedores en
  **Ajustes → Modelos y proveedores**.

Con `mode: manual` y sin cambio en caliente, Nexo no salta a otro backend si el
tuyo falla: te lo dice. Con `mode: auto` puede cambiar según salud, política y
benchmark, y lo deja registrado.

## Nivel 3: configuración avanzada

Usa un archivo `user_models.yaml` (ignorado por Git) para tus preferencias sin
tocar los valores versionados:

```yaml
model_selection:
  mode: manual
  default_backend: local_cpp

local_cpp:
  enabled: true
  base_url: http://127.0.0.1:8080
  performance_profile: performance
```

Y ajustes finos desde la conversación:

```text
/model advanced local_cpp temperature 0.1
/model advanced local_cpp max_context_tokens 16384
```

## Modelos en la nube

Para usar un proveedor cloud:

1. Define el perfil en `models.yaml` o `user_models.yaml` con `api_key_env`
   apuntando al nombre de la variable de tu clave (por ejemplo `OPENAI_API_KEY`).
2. Guarda la clave: como variable de entorno o con `/keys set OPENAI_API_KEY`
   (o en el Desktop). Nunca la pegues en un YAML.
3. Permite la nube: `NEXO_ALLOW_CLOUD_FALLBACK=1`. Por defecto Nexo te pedirá
   confirmación antes de cada envío, mostrando el destino, el modelo y qué se
   envía.

`/keys` lista las claves enmascaradas, `/keys test <nombre>` prueba la conexión y
`/keys delete <nombre>` la borra. Si el proveedor rechaza una clave nueva (401/403),
Nexo vuelve a la anterior automáticamente.

## Respuestas en streaming

Cuando la superficie solicita streaming (por ejemplo Desktop o TUI), Anthropic,
Ollama, llama.cpp y los proveedores OpenAI compatibles entregan el texto por
fragmentos. El endpoint debe implementar el protocolo correspondiente: SSE de
Chat Completions para OpenAI compatibles/llama.cpp, o NDJSON para Ollama.

Las llamadas nativas a herramientas también pueden recibirse en streaming.
Sus argumentos se ensamblan y validan al finalizar, antes de devolverlos al
runtime y aplicar su política de ejecución. El callback de texto no expone
argumentos ni campos de razonamiento separados del proveedor.

Una conexión cortada sin finalización se reporta como error. Tras emitir texto,
Nexo no reinicia la respuesta ni mezcla un proveedor de fallback. La cancelación
es cooperativa; el transporte comprueba la señal entre lecturas y conserva el
timeout del perfil mientras espera datos. El transporte limita el stream a 8 MB,
cada línea a 1 MB y 200.000 líneas; admite hasta 16 llamadas, con 20.000 caracteres
de argumentos por llamada. Exceder un límite produce un error, sin ejecutar una
llamada recortada. Las métricas reales se conservan si el endpoint las reporta;
en caso contrario se mantiene la estimación local.

## Esfuerzo de razonamiento

`/effort none|low|medium|high|xhigh` ajusta cuánta profundidad usa Nexo en el
siguiente turno (más esfuerzo = más contexto y más iteraciones). Añade `--global`
o `--project` para cambiar el valor por defecto.

Además del presupuesto interno, cuando el proveedor declara un parámetro nativo
de razonamiento, el valor viaja al API (verificado contra la documentación
oficial de cada proveedor):

| Proveedor | Parámetro | Niveles |
|---|---|---|
| Anthropic | `output_config.effort` | según el modelo (fail-closed) |
| OpenAI, xAI, DeepSeek, Moonshot, MiniMax, Gemini | `reasoning_effort` | `low`, `medium`, `high` |
| OpenRouter | `reasoning.effort` | `low`, `medium`, `high`, `xhigh` |
| Z.AI (GLM-4.6+) | `thinking.type` | `low`/`none` apagan; el resto enciende |
| Qwen (Qwen3 híbridos) | `enable_thinking` | `low`/`none` apagan; el resto enciende |
| Ollama | `think` | `low`, `medium`, `high`; `none` apaga |

Limitaciones honestas: un nivel que el proveedor no declara (por ejemplo
`xhigh` en OpenAI) cancela el envío antes de gastar nada, con un error
accionable; `none` solo viaja donde existe un apagado explícito; los endpoints
OpenAI-compatibles genéricos, LM Studio, Jan y llama.cpp no reciben ningún
parámetro (llama.cpp no lo soporta por petición) y `/effort` queda como
presupuesto interno. La declaración es por proveedor: un modelo concreto puede
rechazar el parámetro y el error del endpoint se muestra tal cual. La excepción
es Ollama: si el modelo no admite razonamiento (por ejemplo `qwen2.5`), el
servidor rechaza `think`; Nexo reintenta esa misma petición sin `think` y
recuerda el modelo mientras Nexo siga abierto. `none` (`think: false`) lo aceptan
todos los modelos.

## Más información

- Problemas frecuentes: [Solución de problemas](troubleshooting.md).
- Referencia técnica completa: [model-configuration.md](../model-configuration.md)
  y [anthropic-provider.md](../anthropic-provider.md).
