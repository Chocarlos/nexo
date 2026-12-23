# Solución de problemas

🌐 **Español** · [English](troubleshooting.en.md)

El primer paso casi siempre es:

```powershell
nexo doctor
```

`doctor` revisa Python, entorno, permisos, Ollama, modelos, licencia, Skills y
configuración, y dice qué falta y cómo arreglarlo. Con `--json` produce una salida
legible por herramientas.

## Instalación

**La terminal no encuentra `nexo`.**
El comando vive en el entorno virtual: actívalo (`.venv\Scripts\Activate.ps1` en
Windows, `source .venv/bin/activate` en Linux/macOS). Como alternativa, ejecuta
`python -m nexo.cli <comando>` desde la raíz del repositorio.

**`nexo ui` no muestra la pantalla completa.**
Falta el extra de Textual (`pip install -e ".[tui]"`) o no estás en una terminal
interactiva real. Sin ellos `nexo ui` muestra una vista de paneles de solo
lectura, a propósito.

**`nexo product-check` termina con código 1.**
Es estricto por defecto: un aviso bloqueante devuelve 1. Lee el reporte en
`.test_tmp/product-check/`. Desde un wheel instalado es normal un aviso sobre el
Desktop, porque el wheel no incluye sus fuentes.

## Modelos

**Ollama no responde.**
Comprueba que está en marcha (`ollama list`) y que `OLLAMA_BASE_URL` apunta a él
(por defecto `http://localhost:11434`). Nexo arranca igual sin Ollama; solo no podrá
responder con un modelo local.

**"Modelo no verificado" en `doctor`.**
Descarga el modelo que usa tu perfil (`ollama pull llama3`,
`ollama pull deepseek-coder-v2:16b`) o cambia el modelo en `user_models.yaml`.

**Elegí llama.cpp (`/model set backend local_cpp`) y no responde.**

1. Revisa `/model doctor` o `GET /models/providers`.
2. Comprueba que `base_url` apunta al servidor correcto y que el perfil está
   habilitado (`local_cpp.enabled: true` en `user_models.yaml`).
3. Prueba la conexión:

   ```powershell
   python scripts/smoke_llamacpp.py --endpoint http://127.0.0.1:8080
   ```

   Si no responde, imprime `SMOKE_SKIPPED`.

**En modo manual no cambia a otro backend cuando el mío falla.**
Es lo esperado con `mode: manual` y `allow_runtime_switching: false`. Verás:
`llama.cpp no respondio y el modo manual esta activo. No cambie de backend automaticamente.`

**El fallback a la nube aparece desactivado.** Revisa:

- `base_url` y `api_key_env` del perfil, y que la clave exista (variable de entorno
  o `/keys`);
- `NEXO_MODEL_PRIVACY_MODE` (por defecto `local_first`);
- `NEXO_ALLOW_CLOUD_FALLBACK=1`, que autoriza el envío a la nube;
- `NEXO_ASK_BEFORE_CLOUD`, que pide aprobar cada envío (activo por defecto; `=0`
  lo desactiva).

Nexo nunca muestra la clave completa en logs ni en la API.

**`user_models.yaml` está roto.**
Nexo conserva `models.yaml` y lo indica en `/doctor`. Corrige el YAML o borra el
archivo para volver a los valores por defecto.

**¿Ollama o llama.cpp?**
Ollama es la vía más simple. llama.cpp conviene si quieres ajustar `threads`,
`batch_size` o `gpu_layers`, tienes hardware limitado o quieres un servidor
OpenAI-compatible sin Ollama. Para medir tu equipo:

```powershell
python scripts/benchmark_backends.py
```

El resultado se guarda en `.nexo_data/<project-id>/benchmarks/model_backends.json`. Para verificar el gate offline de seguridad/integridad A/B o lanzar una comparativa controlada A/B por consola:

```powershell
python scripts/check_eval_gate.py
python benchmarks/eval_ab_campaign.py --offline-simulated --repeats 3 --output-dir artifacts/ab
```

En Ola 4 contra endpoints reales locales o cloud autorizados por I4, usa `python benchmarks/eval_ab_campaign.py --live-strict --repeats 3`.

## API local y Console

**"No se pudo abrir el puerto".**
Otro proceso (u otra instancia de Nexo) lo usa. Cambia de puerto
(`--http-port 7655`) o cierra la instancia anterior.

**La API responde 401.**
Falta el token o no es el de esta sesión: cambia en cada arranque. Usa el que
imprimió la terminal o fija uno con `NEXO_HTTP_TOKEN`.

**La API responde 503.**
El runtime está ocupado en otra operación; reintenta tras unos segundos
(`Retry-After: 2`).

## Desktop

**El Desktop no arranca el motor.**
Necesita un Python con Nexo instalado. Por defecto usa el `.venv` del repositorio;
para otro intérprete define `NEXO_PYTHON`.

**Windows avisa de un "editor desconocido" al instalar.**
Es esperable en el instalador sin firma. Comprueba primero su SHA-256 con el
publicado y sigue los pasos de [Distribución del Desktop](../desktop-release.md).
No desactives políticas de seguridad del sistema para instalarlo.

## Datos antiguos

**Mi proyecto tiene `.chatbot_data/` en vez de `.nexo_data/`.**
Es de una versión anterior. Nexo la sigue usando sin crear otra; `nexo doctor`
explica cómo renombrarla a mano si quieres.

## ¿Sigue sin funcionar?

Abre un issue con la salida de `nexo doctor --json` (revísala antes: Nexo redacta
secretos, pero comprueba que no haya nada que no quieras compartir).
