# Datos y privacidad

🌐 **Español** · [English](data-and-privacy.en.md)

Nexo es local-first: tu código, tus conversaciones y tus adjuntos se quedan en tu
equipo salvo que tú autorices otra cosa.

## Qué sale de tu equipo

**Por defecto, nada.**

- **Sin telemetría.** Nexo no envía datos de uso. Existe un registro de
  diagnóstico técnico opt-in (`NEXO_DIAGNOSTICS_ENABLED=1`) que se escribe solo en
  local y nunca guarda prompts, respuestas, contenido de archivos, rutas ni
  secretos.
- **Modelos locales.** Con Ollama o llama.cpp, la inferencia ocurre en tu máquina.
- **Nube solo con permiso.** Usar un proveedor cloud requiere configurarlo,
  permitirlo (`NEXO_ALLOW_CLOUD_FALLBACK=1`) y, por defecto, aprobar cada envío.
  La aprobación muestra destino, proveedor, modelo, retención y la lista de
  adjuntos antes de enviar nada. Puedes bloquear la nube por proyecto, y
  `NEXO_MODEL_PRIVACY_MODE=privacy_strict` la bloquea siempre.
- **Red real desactivada.** La búsqueda web y GitHub son opt-in; cada consulta
  aprobada queda auditada con sus citas.

## Adjuntos

- Nexo trata cada adjunto por un identificador opaco: nunca envía la ruta de tus
  archivos al modelo ni la muestra en la interfaz.
- Adjuntar un archivo **no** autoriza subirlo a la nube: eso sigue pidiendo
  aprobación.
- El análisis semántico local de imágenes, audio o PDF escaneados es opcional
  (`NEXO_ATTACHMENT_LOCAL_SEMANTICS`) y usa un modelo local.

## Qué se guarda y dónde

| Qué | Dónde |
|---|---|
| Historial, índice, misiones, reportes y trazas de un proyecto | `.nexo_data/` dentro del proyecto |
| Conversaciones, adjuntos y espacio temporal | Carpeta de datos de Nexo: `%LOCALAPPDATA%\Nexo` (Windows), `~/Library/Application Support/Nexo` (macOS), `~/.local/share/nexo` (Linux) |
| Licencia | `%LOCALAPPDATA%\Nexo\license.json` o `~/.config/nexo/license.json` |
| Preferencias | `user_config.json` en `%APPDATA%\Nexo\` o `~/.config/nexo/` |
| Claves de API | Almacén del sistema (DPAPI en Windows, llavero en Linux/macOS) |

Antes de guardar o mostrar logs, trazas y reportes, Nexo redacta claves, tokens y
contraseñas. Las claves de API siempre aparecen enmascaradas.

Esa redacción no garantiza la del contenido enviado: una aprobación cloud puede
autorizar datos sensibles sin redacción interna; el modo Automático también
puede permitirlo, sujeto a la política cloud.

Los snapshots opt-in (`NEXO_PATCH_SNAPSHOTS=1`) conservan preimágenes exactas sin
redactar ni cifrar, por lo que pueden contener secretos; consulta dónde
[borrarlos](permissions-and-safety.md#deshacer-cambios).

Si un sistema no tiene almacén seguro (ni DPAPI ni llavero), Nexo **no** guarda la
clave en un archivo salvo que lo aceptes con `NEXO_ALLOW_FILE_CREDENTIALS=1`; ese
archivo es reversible, no cifrado, y Nexo lo indica.

## Borrar tus datos

- **Un proyecto:** borra su carpeta `.nexo_data/`.
- **Conversaciones y adjuntos:** elimínalos desde el Desktop o borra la carpeta de
  datos de Nexo.
- **Una clave de API:** `/keys delete <nombre>`.
- **La licencia:** `nexo license clear CONFIRM-CLEAR-LICENSE`.

Nexo no mueve ni borra datos por su cuenta. Si un proyecto antiguo tiene
`.chatbot_data/`, Nexo la sigue usando; `nexo doctor` explica cómo renombrarla a
`.nexo_data/` si quieres.

**Para desarrolladores:** [diagnostics-telemetry.md](../diagnostics-telemetry.md),
[project-cloud-policy.md](../project-cloud-policy.md) y
[contracts/conversation-attachments.md](../contracts/conversation-attachments.md).
