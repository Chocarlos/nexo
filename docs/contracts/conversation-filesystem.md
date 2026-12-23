# Contrato de conversaciones, archivos y permisos

🌐 **Español** · [English](conversation-filesystem.en.md)

Estado del contrato: `nexo.conversation_scope` v2 (`CONVERSATION_SCOPE_VERSION`;
los estados v1 se siguen leyendo). La misma politica se usa en runtime, tools,
Desktop, CLI, HTTP y MCP; no existe una taxonomia paralela.

## ConversationScope y datos nativos

Cada conversacion persiste `project_id`, scratch privado, carpeta primaria,
carpetas adicionales, `PermissionMode`, aceptacion de la advertencia de
Automatico, busquedas activas y job interrumpido. Una conversacion nueva comienza
en `ask`; una reabierta conserva su modo y sus carpetas. Las carpetas ausentes se
conservan como `available=false`.

Ubicaciones por defecto:

- Windows: `%LOCALAPPDATA%\Nexo` (fallback `%APPDATA%`);
- macOS: `~/Library/Application Support/Nexo`;
- Linux: `$XDG_DATA_HOME/nexo` o `~/.local/share/nexo`.

`NEXO_DATA_HOME` permite un override explicito. El scratch vive bajo
`conversations/<conversation_id>/scratch`, nunca se anuncia ni indexa como
proyecto. Los estados legacy migran a `ask`; solo conservan un proyecto existente
que estuviera marcado como seleccionado explicitamente. Directorios tecnicos
`nexo-desktop` nunca migran como proyecto.

## Sin proyecto y carpetas de trabajo

La conversacion puede operar sin proyecto. `add_working_directory` agrega una
carpeta activa sin activar inventario, RAG ni instrucciones. `open_as_project` es
la unica transicion que activa esas capacidades. Leer, listar o buscar una ruta
externa no cambia el proyecto; si contiene marcadores de otro proyecto, Nexo
ofrece el comando explicito para abrirlo.

## Matriz central de PermissionModePolicy

| Operacion | `ask` | `accept_edits` | `automatic` |
|---|---|---|---|
| buscar/listar/leer | permitir | permitir | permitir |
| crear/editar dentro de carpetas activas | aprobar | permitir | permitir |
| mover/renombrar dentro | aprobar | permitir salvo sobrescritura | permitir |
| eliminar/sobrescribir | aprobacion estricta | aprobacion estricta | permitir |
| mutar fuera de carpetas activas | aprobacion estricta | aprobacion estricta | permitir |
| ejecutar comandos/scripts | preview y aprobacion | preview y aprobacion | permitir |
| enviar contenido personal/sensible a cloud | preview y aprobacion | preview y aprobacion | permitir |

Automatico omite aprobaciones y sandbox interno. La advertencia reforzada enumera
borrado irreversible, dano al sistema, credenciales y egress cloud, y se confirma
una vez por conversacion. No elude permisos del SO, politicas administrativas,
credenciales ausentes ni recursos sin configurar.

Las rutas se canonicalizan al evaluar y se revalidan justo antes de mutar. Un
symlink, junction, mount o shortcut cuyo destino sale de una carpeta activa se
clasifica como externo en modos seguros; un cambio de destino invalida la
aprobacion. Automatico no agrega otra aprobacion.

## Herramientas publicas

`list_roots`, `list_dir`, `search_files`, `read_file`, `read_many_files`,
`write_file`, `apply_file_diff`, `move_path`, `rename_path`, `delete_path`,
`run_command`, `add_working_directory` y `open_as_project` se registran en
`AgentToolRegistry` y se respaldan con ToolEvidence.

`search_files` soporta `auto`, `name_path`, `content` y `exhaustive`; devuelve
resultados parciales, progreso, raices, errores por raiz, escalamiento y cursor.
Los cursores sobreviven pausa/reinicio y se eliminan al completar, cancelar o
mediante el hook `archive_conversation` del ciclo de archivado. Por defecto solo se
enumeran volumenes locales fijos. Extraibles, red y
rutas explicitas requieren seleccion expresa.

`read_file` usa `FileExtractionRegistry`: texto/codigo, PDF (pypdf opcional),
DOCX/XLSX/PPTX, imagenes con metadatos y OCR opcional, y fallback honesto de
metadatos/MIME. Una lectura sensible nunca pide aprobacion. La actividad de sesion
puede mostrar la ruta exacta; el evento persistente solo contiene categoria,
resultado, timestamp del EventBus y ruta redactada, nunca el contenido.
El contenido local se entrega sin censura al runtime efimero; todos los sinks
persistentes aplican redaccion. En modos seguros, un egress cloud necesita una
concesion ligada y la advertencia indica que el payload aprobado se enviara sin
redaccion; sin concesion no hay egress. Automatico puede enviarlo sin aprobacion,
tal como declara su advertencia reforzada.

### Edicion multiple y busqueda contextual

En Construir y Depurar, `multi_edit_file(path, edits, expected_sha256)` admite
hasta 32 bloques `{"search": "...", "replace": "...", "occurrence": 2}`.
Cada bloque se resuelve contra la misma revision del archivo UTF-8. Omite
`occurrence` si la coincidencia es unica. Si se indica, cuenta desde 1. Un
bloque invalido, un solapamiento, una revision obsoleta o una cancelacion antes
del reemplazo dejan intacto el destino. Se aplican el modo de permisos, el
bloqueo del workspace y los hooks genericos. En modo Preguntar, la Bandeja de
aprobaciones y `/approve` gestionan la decision. La herramienta pertenece al
registro nativo de Nexo. En archivos compatibles el resultado de agente incluye
`diagnostics_ms` y muestra el primer aviso de sintaxis cuando existe.

`read_file(anchors=true)` consigna `expected_sha256` en el resultado de texto
UTF-8 elegible y agrega anclas abreviadas junto al numero de linea. Concatena
los grupos SHA-256 del encabezado cuando el resultado se presenta como texto.
Usa el digest completo para editar. Las anclas solo ayudan a localizar lineas.
`search_files(context=0..10)` devuelve ese numero de lineas por lado para
hasta 16 resultados de contenido, con el simbolo Python contenedor cuando se
puede comprobar. `anchors=true` agrega anclas y el digest al contexto. Las
lecturas y busquedas sin estas opciones conservan su formato anterior.

### Observaciones y objetivos del turno

Las salidas largas redactadas pueden presentar un `obs_id`. Las herramientas
nativas `read_tool_output` y `grep_tool_output` recuperan páginas por
desplazamiento en caracteres. La búsqueda es literal. Cada turno mantiene
hasta 4 MiB y limpia el contenido al terminar, fallar o cancelarse. Las
referencias desconocidas o expiradas se informan explícitamente.
`turn_todo` guarda el identificador, el objetivo, el estado y la condición de
aceptación en un checkpoint de la conversación, separado de esas referencias
efímeras. Los objetivos abiertos se incorporan al final del contexto del turno
y sobreviven a la compactación y al reinicio. Los resultados de herramientas
persisten en el registro de evidencia.

## Cancelacion y recuperacion

Desktop ejecuta turnos y tools en un worker `threading` serializado. Detener
activa un `threading.Event`, pausa busquedas, termina arboles de procesos (grupo de
procesos POSIX; `taskkill /T` en Windows) y guarda un checkpoint. El marcador se
conserva hasta que un ejecutor reclama realmente el job. Al reabrir Desktop, el
bridge prioriza ese job con el mismo permiso; acciones con estado `completed` no
se repiten. Aprobacion, bloqueo o estado terminal cierran la recuperacion y quedan
visibles en actividad. El evento tambien se propaga por contexto de hilo hasta
las llamadas al modelo; los providers cooperativos lo comprueban antes de abrir
la red y entre fragmentos de streaming.

## Superficies versionadas

- Desktop bridge NDJSON `0.7.0`: conversacion, historial restaurado, permisos, carpetas, tools,
  busqueda/cancelacion, progreso y actividad; ver `desktop-bridge.md`.
- CLI: `/permissions`, `/working-directories`, `/add-working-directory`,
  `/open-as-project`, `/roots`, `/search-files`, `/read-file`,
  `/cancel-search` y `/tool`. Una tool directa que muta devuelve preview e ID;
  `/approve-tool <id> [token]` consume una concesion ligada y de un solo uso, y
  `/deny-tool <id>` la descarta. Un `approved` incluido en el JSON se ignora.
- HTTP loopback: `GET /conversation`, `POST /conversation/permission`,
  `/conversation/working-directories`, `/conversation/project`,
  `/searches/<id>/cancel` y `/tools/<tool>/run`.
- MCP: las mismas tools publicas, aprobacion out-of-band ligada al digest y el
  recurso `nexo://conversation`.

## Paquetes QA sin firma

El job CI `desktop QA` construye nativamente y hace smoke del sidecar congelado en
Windows, macOS y Linux. Publica un artefacto `nexo-desktop-qa-<target>` por cada
target de `desktop/target-matrix.json` (por ejemplo
`nexo-desktop-qa-windows-x64`). Son QA sin firma: no implican
Authenticode, Developer ID, notarizacion ni canal de actualizacion. El workflow
configura una retencion de siete dias. Cada descarga incluye los paquetes nativos
(.exe, .dmg o AppImage y .deb, segun el target), `release-mode.json` y un
manifiesto SHA-256 de los archivos incluidos. El arbol desempaquetado se usa en
el smoke del job.

Limitaciones honestas: OCR requiere Pillow/pytesseract y el binario Tesseract;
PDF textual requiere pypdf; permisos/ACL y nombres reservados siguen las reglas
del SO; macOS clasifica entradas de `/Volumes` como extraibles en esta primera
version; ubicaciones de red solo se incluyen por seleccion expresa.
