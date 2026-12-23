# Herramientas por texto

🌐 **Español** · [English](text-tools.en.md)

El turno de chat y la fase de herramientas de los subagentes pueden usar JSON por texto además de llamadas nativas. Las misiones conservan su protocolo.

Por defecto (`NEXO_TOOL_TRANSPORT=auto` o sin variable), un proveedor que anuncia tools conserva el transporte nativo. Si no las anuncia usa texto. Ollama recuerda por instancia/modelo los rechazos HTTP 400 «does not support tools» y reintenta esa misma solicitud por texto. Reiniciar el proveedor borra esa memoria. Otros servidores que anuncian soporte y después rechazan la petición no tienen detección automática del rechazo.

Para forzar texto en CLI, HTTP o Desktop, define `NEXO_TOOL_TRANSPORT=text` en el entorno del proceso Nexo antes de arrancarlo. No requiere modificar los modelos ni descargar otros.

El manifiesto se obtiene del registro según modo (turno) o allowlist (subagente), con esquemas completos, JSON compacto y descripciones de hasta 160 caracteres. Ollama recibe `format` con JSON Schema. Otros proveedores reciben las instrucciones JSON; se acepta un bloque Markdown que contenga un único objeto JSON. No se extraen llamadas de prosa arbitraria. La salida tiene `content` y `tool_calls`; cada llamada contiene `name` y `arguments` (objeto). Una respuesta inválida no ejecuta nada. Máximo 64.000 caracteres y ocho llamadas por respuesta en el parser; el formato de Ollama solicita una llamada por paso y conserva los esquemas completos de argumentos. El loop conserva su presupuesto y reintento acotado. Las observaciones siguen redactadas y limitadas; se envían como datos de texto con su antecedente.

Los argumentos del modelo siguen siendo no confiables: se eliminan claves de control y la ejecución atraviesa `AgentToolRegistry.execute`. El modelo no puede concederse `approved`. Los efectos pueden detener el turno en aprobación requerida; el transporte no concede permisos ni añade una reanudación de aprobaciones. En subagentes los bloqueos quedan como evidencia.

La estimación del prompt incluye manifiesto y overhead del protocolo (aproximación por caracteres, no tokenizer). Ollama recibe `num_ctx` del `max_context_tokens` positivo del perfil; un `advanced.num_ctx` o `advanced.options.num_ctx` explícito conserva prioridad. Una ventana pequeña puede no admitir todo el manifiesto: la selección existente por modo/allowlist reduce la exposición, pero no hay descubrimiento progresivo ni garantía de cabida. La salida puede ser semánticamente incorrecta aunque el JSON sea válido.

Sonda manual, sin descargas y sin autoaprobar efectos:

```powershell
$env:PYTHONPATH = (Get-Location).Path
python scripts/benchmark_text_tools.py --model qwen3:4b --output C:/ruta/evidencia.json
```

Crea un proyecto temporal fuera del checkout, usa el ModelCaller productivo, el seam del turno y el mini-loop del subagente, y conserva el ledger. Mide solicitudes válidas al caller y latencia total por llamada (incluye carga y reintentos), no precisión estadística ni éxito de pruebas bloqueadas. No sirve como benchmark entre modelos. DeepSeek Coder no se probó: el usuario canceló su descarga y pospuso esas pruebas. Consultar la evidencia de la entrega para las mediciones Qwen; estas no acreditan todos los modelos ni las superficies gráficas.

La sonda usa un manifiesto del fixture limitado a `read_file`, `search_repo` y `run_tests`; no mide el coste del manifiesto completo de BUILD.

[Ollama: structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

El registro traduce los hints `list[T]` reconocidos a arrays con items tipados; `run_tests.paths` se anuncia como lista de strings.

Medición local del 30-10-2026: una corrida de Qwen2.5:7b en CPU, contexto 8192 y manifiesto de tres herramientas completó lectura, búsqueda y una prueba unittest tanto en el turno como en el mini-loop del subagente (6/6 ejecuciones correctas; dos registros run_tests con outcome=pass en el ledger). No es una tasa poblacional de fiabilidad. Qwen3:4b produjo JSON válido, pero repitió lecturas y no completó el flujo. DeepSeek sigue sin probarse. Las latencias compartiendo máquina con otras comprobaciones no constituyen un baseline aislado; la entrega conserva las corridas fallidas y exitosas.

En esa corrida, las cuatro solicitudes al modelo tardaron 26,370 / 151,736 / 20,269 / 72,611 segundos; 4/4 respuestas al caller fueron válidas. La carga inicial y otras comprobaciones pueden influir en esos tiempos.

La entrega se reconcilió con el loop nativo y la continuidad de subagentes de Ola 8. El breaker de lecturas consulta ahora las specs reales del registro (tupla), y el mini-loop evita reejecutar lecturas iguales sin cambios. El ajuste de una llamada por paso sigue pendiente de medición con modelos reales; las cifras anteriores corresponden a la versión inicial. Las pruebas con DeepSeek se pospusieron por petición del usuario.
