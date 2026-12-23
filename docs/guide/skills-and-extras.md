# Skills y extras

🌐 **Español** · [English](skills-and-extras.en.md)

Nexo se puede ampliar de dos formas: **Skills**
(guías de trabajo en texto, sin código) y **extras** (capacidades pesadas
opcionales, instaladas solo si las pides).

## Skills

Para activar una Skill en la conversacion con `/skill <id>` y conocer los modos de auditoria y
cumplimiento de tools, consulta [Skills ejecutables](../skill-runtime.md).

Una Skill es un documento (`SKILL.md` + `manifest.json`) que le enseña a Nexo cómo
abordar un tipo de tarea. Cargarla **no ejecuta código**: Nexo solo lee el texto,
valida el manifiesto y calcula un digest.

Nexo trae nueve Skills incluidas: exploración del repositorio, planificación,
implementación, depuración, testing, revisión de código, revisión de seguridad,
documentación y preparación de releases.

```powershell
nexo skills list                 # catálogo
nexo skills info <skill>         # detalle
nexo skills verify <skill>       # comprobar integridad
nexo skills enable <skill>       # activar
nexo skills disable <skill>      # desactivar
nexo skills install <zip-o-carpeta> [--sha256 HEX]
nexo skills remove <skill>
```

Lo mismo está disponible con `/skills` en una conversación, en la Console web y en
la Biblioteca del Desktop.

- Las Skills externas se instalan de forma explícita y quedan **desactivadas** hasta
  que las actives.
- Cada Skill declara qué herramientas necesita. Si Nexo usa otra durante una
  misión, lo registra para auditoría (`NEXO_SKILL_TOOL_ENFORCEMENT=audit`, el valor
  por defecto). Todas las acciones siguen pasando por permisos y aprobaciones.

Cómo escribir una Skill: [skills.md](../skills.md).

## Extras

Algunas capacidades necesitan cientos de megas y no forman parte del núcleo:

| Extra | Qué añade | Tamaño aprox. |
|---|---|---:|
| `document-conversion` | Conversión local de documentos Office heredados con LibreOffice | ~365 MB |
| `universal-extraction` | OCR, audio, formatos científicos y multimedia | ~484 MB |

```powershell
nexo extras list                    # extras conocidos y su estado
nexo extras install <ruta.zip> [--sha256 HEX]
nexo extras verify <id>
nexo extras remove <id>
nexo extras rollback <id>
```

- La instalación comprueba el SHA-256 del ZIP (si lo indicas) y calcula el del
  contenido instalado.
- Los extras pueden ejecutar conversores y analizadores locales con los permisos
  del usuario; sus límites propios no equivalen al aislamiento de comandos del
  agente.
- Nexo no descarga binarios pesados por su cuenta. Los bundles de estos dos extras
  todavía no se publican en un catálogo: el comando lo indica en vez de bajar un
  archivo no verificado.

Más detalle en [extras.md](../extras.md).

## Plugins de comandos

Para añadir comandos `/` propios existen los plugins. A diferencia de las Skills,
**sí ejecutan código Python** dentro de Nexo, así que vienen desactivados y
requieren una decisión explícita. Ver [plugins.md](../plugins.md).
