# Nexo en la terminal

🌐 **Español** · [English](terminal.en.md)

La terminal es la forma más directa de trabajar con Nexo: conversación y paneles
de estado en la misma pantalla, sin salir de tu consola.

## Arrancar

```powershell
nexo run      # cara de terminal (requiere TTY y nexo[tui])
nexo ui       # cara de terminal (requiere TTY y nexo[tui])
```

La cara a pantalla completa usa [Textual](https://textual.textualize.io) y viene
en un extra:

```powershell
pip install -e ".[tui]"
```

Sin el extra, sin una terminal interactiva real o dentro de CI, Nexo no se
bloquea: `nexo run` y `nexo ui` explican qué instalar y terminan con código 2;
para un turno sin interfaz usa `nexo exec`.

Cuando la conversación tiene un punto de recuperación pendiente, Nexo abre
**Trabajo interrumpido**. Elige **Reanudar**, **Descartar** o **Más tarde**.
El foco inicial queda en **Más tarde**. Si Nexo no puede comprobar el alcance,
los permisos o los archivos del punto de recuperación, solo ofrece descartarlo.
Para volver a decidir tras elegir **Más tarde**, vuelve a abrir la TUI.

## La cara de terminal

La cabecera muestra proyecto, conversación, modelo, esfuerzo, proveedor y pendientes.
La navegación ofrece **1 Inicio, 2 Chat, 3 Bandeja, 4 Revisión, 5 Misiones,
6 Biblioteca, 7 Memoria, 8 Actividad y 9 Ajustes**. Chat tiene un compositor
multilínea; Ajustes reúne modelos, credenciales, nube, aislamiento, ejecución,
apariencia, canal de versión y licencia.
La terminal abre en **Inicio**, con las conversaciones recientes. El primer
mensaje enviado desde Inicio crea una conversación. Desde Chat, los mensajes
se envían a la conversación abierta.

Las nueve secciones están conectadas al bridge. Modelos, Diagnóstico, Grafo,
Adjuntos, Permisos y Conversaciones tienen también pantallas auxiliares.
Al enviar desde otra sección, la terminal abre Chat para mostrar la respuesta.

El panel de contexto de 34 columnas muestra etapa y pasos completados de la
misión, aprobaciones pendientes y procesos. Se hidrata al conectar y se actualiza
con eventos del bridge, sin sondeo periódico. A partir de 120 columnas aparece lateralmente. Entre 84 y 119 se
abre como superposición con Ctrl+B. Por debajo de 84 se abre como cajón.
El dock de aprobación permanece encima de la entrada en todos los tamaños.

Detalles útiles:

- **Arranque progresivo.** La pantalla aparece mientras el motor y el catálogo
  se preparan. El compositor conserva el borrador hasta que puedas enviarlo.
- **Respuesta en vivo.** El borrador muestra Markdown según llegan los tokens;
  al terminar, el mensaje final lo sustituye. Los pasos se pliegan con Enter
  o clic y las filas de herramientas muestran su resultado. El contenido se
  muestra como texto: los enlaces de Markdown no se abren desde el chat.
- **Compositor.** Crece hasta seis líneas. Puedes pegar varias líneas sin
  enviarlas. Arriba y Abajo recorren el historial desde la primera o última
  línea. Escribe `/` para buscar comandos del catálogo de la conversación,
  o `@` y rutas relativas para sugerencias del directorio principal. Tab
  inserta una sugerencia; no ejecuta el comando. Las sugerencias se descartan
  al cerrar la lista o cambiar la consulta.
- **Chips.** Debajo de la entrada ves modelo, esfuerzo, modo, permisos, red,
  adjuntos y contexto cuando hay datos de uso. El conteo refleja el lote
  que acompaña al siguiente mensaje. Usa Tab y las flechas para elegir un chip,
  Enter para abrir su control y Esc para volver al compositor.
- **Nunca se bloquea.** Puedes escribir durante un turno (como mucho un mensaje
  queda en cola) y detenerlo cuando quieras. Si un turno tarda más de 180 s, la
  interfaz te avisa; nunca lanza un segundo turno en paralelo: detén el primero
  para seguir.
- **Solo actividad real.** Misiones y jobs reflejan procesos vivos o
  aprobaciones pendientes; nunca un job fantasma.

### Revisión (4)

La sección Revisión consulta el mismo snapshot del bridge que Desktop
(`review.get`): cambios del árbol de trabajo agrupados (confirmados,
modificados y sin seguimiento), puntos de restauración observados por la
conversación y worktrees del proyecto con su misión dueña.

- **Cambios.** Un archivo por fila con su grupo; el detalle muestra rama y
  grupos. El contrato no entrega diff por archivo: los diffs disponibles son
  los de los puntos de restauración y se pintan inertes (sin marcado
  interpretado) con numeración y conteo `+N −M`.
- **Puntos de restauración.** Cada punto muestra identificador, fecha,
  restaurabilidad y diff. **Restaurar no vive en esta vista**: usa el flujo
  gobernado de restauración (`restore_patch`) con su aprobación.
- **Worktrees.** Rama, estado de cambios, misión y limpieza. Borrar un worktree
  es destructivo: `d` pide el plan al runtime y abre una confirmación estricta
  donde debes **teclear exactamente** el token mostrado (`remove <nombre>`).
  Se pierden los cambios sin confirmar y las ramas sin fusionar. Si el worktree
  tiene cambios conocidos o el estado es desconocido, la acción ni se ofrece y
  se explica el motivo. El resultado se muestra tal como lo devuelve el
  runtime, incluidos los fallos.

La vista se refresca al terminar turnos, al cambiar el estado del runtime y
tras un borrado. Si Git no está disponible o el proyecto aún no está abierto,
la causa se muestra en el propio grupo.

### Adjuntos

Abre el panel con el chip **adjuntos N**, con **Adjuntar archivo** en la paleta
(Ctrl+K) o con **/attach**. Completa una ruta relativa al directorio principal
o escribe una ruta absoluta de la conversación. **/attach <ruta>** inicia la
copia directamente. Al pegar o soltar una ruta en el compositor, el panel la
rellena para que la confirmes con Enter. El texto normal sigue en el borrador.

El siguiente mensaje de chat incluye el lote. El contador se limpia cuando el
bridge acepta el mensaje. **Quitar** pide confirmación y **Cancelar lote**
permite detener una copia pendiente. **Texto** muestra la extracción y permite
corregirla cuando existe una revisión del artefacto. La TUI muestra metadatos y
texto extraído. Abrir o revelar el archivo en el sistema y las miniaturas
quedan fuera de la paridad de la terminal.

El bridge rechaza orígenes fuera de los directorios autorizados, archivos
sensibles y contenedores cifrados de Nexo. La TUI muestra el error y permite
corregir la ruta o volver a intentar.

### Actividad (8)

La sección Actividad consulta el mismo snapshot de observabilidad que Desktop
(`observability.get`): registro de actividad del proyecto, ejecuciones,
salidas de red, bloqueos de workspace y métricas. Todo el texto llega ya
redactado del runtime y se pinta inerte.

- **Registro.** Líneas recientes del `activity.log` con hora, nivel y mensaje;
  el detalle muestra la línea completa. Cuando el runtime indica truncado, se
  avisa y se muestra el final del registro.
- **Ejecuciones.** Jobs con estado coloreado, objetivo, modelo y tokens; el
  detalle añade fechas e identificador.
- **Salidas de red.** Egresos a proveedores y auditoría web, con el alcance de
  egreso (`persistent`) visible cuando el bridge lo informa.
- **Bloqueos.** Locks de workspace sin tokens: objetivo, modo, estado y
  expiración.
- **Métricas.** Misiones completadas/fallidas, bloqueos de seguridad, tokens y
  uso por modelo, presentados con barras de texto.

El refresco es por evento (fin de turno, cambio de runtime) y manual con `r`;
no hay sondeo periódico. Cada categoría muestra su propio estado de carga,
vacío o error.

### Diagnóstico (F5 o Ctrl+K)

La pantalla Diagnóstico (abrible con `F5` desde Actividad o desde la paleta
Ctrl+K) reúne el estado del producto y las acciones de mantenimiento, sobre
`diagnostics.get`, `diagnostics.run` y `diagnostics.action`.

- **Entorno.** Versión de Nexo y del protocolo, carpetas, aislamiento efectivo,
  API local, licencia y versión instalada, tal como las devuelve el runtime.
  `r` vuelve a consultar el entorno.
- **Informe.** `d` ejecuta el doctor y `p` el chequeo de producto: las
  comprobaciones aparecen en vivo a medida que progresan y el informe final
  muestra su estado y las rutas generadas. `c` deja de esperar de forma honesta:
  el chequeo puede seguir en el runtime y su resultado tardío ya no se muestra.
- **Mantenimiento.** Importar o borrar la licencia, buscar paquetes de
  actualización, verificarlos, aplicarlos y revertir a una versión anterior.
  Toda acción que cambia algo es gobernada: la primera respuesta entrega un
  token literal que debes **teclear exactamente** (`CONFIRM-CLEAR-LICENSE`,
  `APPLY-RUNTIME-UPDATE`, …) tras leer qué va a cambiar. Un paquete sin firma
  válida o una instalación no disponible no ofrecen aplicar. La licencia se pega
  en un campo oculto. La confirmación identifica el paquete o versión; cerrar la
  pantalla o cambiar de conversación invalida el flujo. Los resultados se muestran tal cual los devuelve el
  runtime, incluidos los fallos.

`F4` abre Actividad y `F5` abre Diagnóstico desde cualquier sección principal.

### Modelos y credenciales (`F2`)

La pantalla **Modelos** (`F2`, el botón de modelo en la cabecera, la paleta
`Ctrl+K` o el acceso dentro de Ajustes) opera sobre el catálogo y la gestión del
bridge (`model.list`, `model.set`, `model.action`) **por conversación** (no
existe predeterminado global desde la interfaz).

- **Catálogo y proveedores.** Agrupa los objetivos reales por proveedor
  (`ollama`, `llamacpp`, `openai_compatible`, `anthropic`) mostrando su alcance
  (`local` o `nube`), capacidades y motivo real de bloqueo cuando no están listos.
- **Gestión de perfiles (`model.action`).** Inspección de perfiles activos,
  benchmark local, prueba de conexión, descarga de modelos Ollama locales y
  orden de respaldo (`fallback_order`). Las operaciones que modifican estado o
  usan red exigen confirmación escrita con token estricto (`models`).
- **Credenciales (`credentials.*`).** La pestaña de credenciales en Modelos y
  Ajustes lista únicamente nombres, estado de disponibilidad, respaldo (`DPAPI`,
  llavero o entorno) y perfiles asociados. Para guardar o actualizar un secreto
  se abre un diálogo aislado con entrada oculta (`password=True`) que limpia el
  valor tras enviarlo o cancelarlo y nunca pasa por el chat, historial del
  compositor, eventos del bridge, logs ni capturas. Las credenciales definidas
  por entorno no se borran desde la TUI; las guardadas piden confirmación antes
  de eliminarse (`credentials.delete`).

`/keys set NOMBRE` abre el diálogo oculto. Si pegas un valor junto al comando,
se descarta y se indica que uses Ajustes → Credenciales; no se envía ni se encola.

### Ajustes (9)

Sustituye las pestañas heredadas de configuración y agrupa ocho bloques:

- **Modelos y Credenciales.** Resumen de la conversación activa, acceso directo a
  Modelos (`F2`) y gestión de credenciales enmascaradas.
- **Nube y red (`cloud.policy.get/set`).** Muestra si el proyecto hereda la
  política global, si requiere renovar consentimiento o qué datos pueden salir.
  El bridge prepara cada cambio para el proyecto y pide teclear `permitir nube`
  o `revocar nube`. El plan caduca y solo se puede usar una vez.
- **Aislamiento (`isolation.get/set`).** Modo de sandbox (`untrusted_only`,
  `auto`, `strict`), sesión (`oneshot`, `persistent`), proveedor, opción de
  host tras aprobación y límites de recursos. Si el tier está en `detecting`,
  la pantalla sondea de forma acotada; las opciones fijadas por entorno se
  bloquean con aviso; los cambios que requieren reiniciar el runtime lo
  indican. El bridge pide teclear `confirmar aislamiento` con el plan de cambios
  visible, y rechaza el plan si las preferencias cambiaron mientras estaba abierto.
- **Ejecución (`parallelism.set`).** Selector de paralelismo máximo (`1`–`8`
  conversaciones simultáneas) validado en el bridge, junto con el nivel de
  esfuerzo (`Ctrl+E`).
- **Apariencia.** Cambio local en vivo entre tema oscuro, claro o sistema sin
  tocar el bridge (`NEXO_THEME` sigue seleccionando el inicial al arrancar).
- **Canal de versión (`release.channel`).** Comprobación explícita en GitHub
  Releases (`owner/repo`) y descarga verificada por SHA-256 con confirmación
  escrita (`download <versión>`). Nexo nunca ejecuta instaladores de forma
  automática ni consulta la red al iniciar. Cancelar la descarga libera el
  permiso en el servidor.
- **Cuenta y licencia.** Estado de licencia en solo lectura vía
  `diagnostics.get`, con acceso a Diagnóstico (`F5`) y referencia al comando
  CLI `nexo license`.

### Paleta global (`Ctrl+K`)

La paleta busca las nueve secciones, las pantallas auxiliares, las acciones
registradas y los botones de la pantalla actual. Escribe el nombre, elige con
las flechas y pulsa Enter. Puedes crear o elegir conversación, cambiar modelo,
esfuerzo o modo, abrir Bandeja, cancelar una misión y ejecutar diagnóstico.
Las acciones conservan sus confirmaciones y vuelven a comprobar el contexto.

Los comandos disponibles de la conversación aparecen con su uso y descripción.
Elegir uno prepara el compositor sin enviarlo y conserva un borrador existente.
Modelo, esfuerzo, credenciales y conversaciones abren sus controles específicos.

### Hilos del proyecto

Usa `/thread list` para ver los hilos del proyecto con su modelo, esfuerzo y
estado. `/thread spawn --title "Revisor" --effort high Lee app.py` crea una
conversación secundaria y arranca el encargo en segundo plano sin cambiar el
foco. Con `--model` puedes elegir un modelo local disponible.

Usa `/thread send <id> --run Lee los cambios` para continuar en ese hilo en
segundo plano y `/thread inbox` para leer sus respuestas. Si el hilo requiere
aprobación, abre esa conversación y revisa su Bandeja.

### Teclas

| Tecla | Acción |
|---|---|
| `Enter` | Completa una sugerencia parcial o envía el mensaje |
| `Ctrl+J` / `Alt+Enter` | Nueva línea sin enviar |
| `Tab` | Acepta una sugerencia, o mueve el foco si no hay sugerencia |
| `F1` | Ayuda |
| `Ctrl+O` | Conversaciones |
| `F2` | Modelos; dentro del selector, renombrar la conversación seleccionada |
| `Ctrl+E` | Cambiar el esfuerzo de la conversación abierta |
| `F3` | Bandeja |
| `1`–`9` | Cambiar sección con el foco fuera de campos de texto |
| `↑↓` `Tab` `r` `d` | En Revisión: recorrer filas, cambiar de grupo (Cambios/Restauración/Worktrees), refrescar y borrar el worktree seleccionado (confirmación tecleada) |
| `Tab` `r` `F5` | En Actividad: alternar riel/tabla/detalle, refrescar y abrir Diagnóstico |
| `d` `p` `c` | En Diagnóstico: ejecutar doctor, chequeo de producto y dejar de esperar |
| `Ctrl+B` | Mostrar u ocultar el panel de contexto |
| `F4` | Actividad |
| `F5` | Diagnóstico |
| `Ctrl+K` | Paleta global de pantallas, acciones y comandos |
| `Esc` | Cierra ventanas y paleta; con un turno en curso, dos pulsaciones seguidas lo detienen (nunca sale de la app) |
| `Ctrl+C` | Copia el texto seleccionado. Sin selección, detiene el turno. Con trabajo de fondo, avisa y conserva la TUI abierta; sin trabajo, sale |
| `Ctrl+Q` | Salida explícita; cerrar la TUI también cierra sus ejecutores |

También puedes detener el turno escribiendo `/cancel` (o `/stop`, `/detener`).

### Misiones y procesos

Abre **5 Misiones** desde la navegación o la paleta. El catálogo paginado muestra
objetivo, estado y antigüedad de la última actualización. Enter selecciona una
misión; **Abrir chat** abre su conversación. **Actualizar** vuelve a consultar
el bridge y **Más** carga la página siguiente. **Nueva** lleva al compositor para
escribir `/mission new <objetivo>`.

El detalle muestra etapa y pasos completados cuando el bridge tiene una
proyección estructurada de esa misión. El presupuesto de pasos no es un
porcentaje de avance. Las misiones históricas conservan **Informe** y los
subagentes de la selección; el informe es Markdown inerte y sus enlaces no abren
el navegador. Para consultar una misión de otra conversación, abre primero su chat.

**Reanudar** (`r`) solicita la continuación al runtime. **Cancelar…** (`c`) exige
confirmación y conserva los cambios ya aplicados. Los estados desconocidos
deshabilitan las acciones. Esc doble y Ctrl+C controlan el turno de chat: no
cancelan una misión de fondo. Para esta última, usa **Cancelar fondo…** en la
tarjeta de contexto (Ctrl+B en estrecho), que confirma antes de enviar `/cancel`.
El runtime puede tener jobs sin una proyección de misión: no se inventa una fila
del catálogo para ellos y `/cancel` sigue siendo su control explícito.

El panel **Procesos** comparte la pantalla. Selecciona una fila con Enter para
seguir su salida, **Cerrar log** para dejar de seguirla y **Fijar/Seguir** para alternar
el desplazamiento automático. El texto y las secuencias de escape son inertes.
Se conservan como máximo 500 líneas de 1.000 caracteres; las pérdidas del bridge
se indican. Cambiar de pantalla o conversación, terminar el proceso y cerrar
la TUI retiran la suscripción. El contrato actual no ofrece pausa de misión ni
un botón para detener procesos desde este panel.

### Conversaciones

Abre el selector con Ctrl+O o `/sessions`. Busca por título y alterna entre
Activas y Archivadas. Usa `/new` para crear, o Nueva en el selector.
Archivar conserva el historial y permite restaurar la conversación. Borrar
elimina su historial, adjuntos y datos de trabajo. Escribe la confirmación
indicada para archivar, restaurar o borrar.

Espera a que terminen el turno en curso y su mensaje en cola antes de cambiar
de conversación. Si otra instancia tiene abierta la seleccionada, el selector
muestra el motivo y puedes elegir otra o crear una nueva.

Al reabrir, Chat muestra los mensajes guardados en Markdown. Usa **Cargar
anteriores** si hay más páginas. Los pasos y resultados de herramientas se
muestran durante el turno en vivo. Los chips de modo de respuesta y esfuerzo se
guardan por conversación. Usa Ctrl+E para recorrer los niveles de esfuerzo.

Todos los controles pasan por el mismo camino del bridge: aprobar y rechazar
(`/approve`, `/deny`), cambiar el esfuerzo (`/effort`) o gestionar modelos por
conversación desde **Modelos** (`F2`) y credenciales sin pasar secretos por el
chat. Las acciones de confirmación estricta siguen exigiendo que escribas el
texto exacto.

### Sin Textual ni terminal interactiva

`nexo run` y `nexo ui` requieren stdin y stdout interactivos y el extra `[tui]`
instalado (`pip install "nexo[tui]"`). Si falta alguno, muestran el reemplazo en
stderr y terminan con código 2 sin construir el motor. Para un turno sin
interfaz usa `nexo exec "<objetivo>"`. Con `--daemon` o `--http-port`,
`nexo run` aloja servicios siempre sin entrada interactiva, incluso con TTY; para
conversar abre `nexo ui` en otra terminal.

## Bandeja y permisos

Pulsa **F3** o **3** fuera del compositor, escribe **/inbox** o elige **Abrir Bandeja** en Ctrl+K.
La Bandeja muestra los pendientes que el bridge ve, ordenados por antigüedad.
Usa ↑↓ para seleccionar, **d** para abrir el diff numerado y **a** o **r** para
abrir la confirmación. Si el bridge pide un token estricto, escríbelo tal como
aparece. La fila permanece visible hasta la confirmación del bridge. Las
herramientas solicitadas desde otra superficie y los tipos desconocidos
aparecen con el motivo por el que no se pueden decidir allí.

Abre **Permisos** desde el chip del compositor o la paleta. Selecciona un modo,
lee sus consecuencias y pulsa **Confirmar cambio**. El chip muestra el modo
aplicado. En Ctrl+K, **Anadir carpeta** amplía las carpetas de la conversación
y **Abrir como proyecto** cambia el proyecto activo. Indica una carpeta local
absoluta y confirma la solicitud que devuelve el bridge.

**Ejecutar herramienta** permite listar carpetas, leer un archivo o ejecutar
las pruebas de un archivo. Las solicitudes de aprobación se confirman en el
mismo diálogo. **Parches de la conversacion** muestra los parches observados
por el bridge. La restauración se gestiona en Revisión.

## Siguiente paso

- [Referencia de comandos](commands.md)
- [Permisos y seguridad](permissions-and-safety.md)

## Modo demo

Para comparar el shell con datos de ejemplo en una terminal interactiva:

```powershell
$env:NEXO_TUI_DEMO = "1"
nexo ui
Remove-Item Env:NEXO_TUI_DEMO
```

La cabecera identifica DEMO. La conversación, misión, aprobación y procesos son
sintéticos. Las acciones disponibles responden dentro de la demostración.
El tema se selecciona con `NEXO_THEME=dark` o `NEXO_THEME=light`.

## Biblioteca y Memoria

Pulsa **6** para Biblioteca y **7** para Memoria con el foco fuera del compositor.
Usa el riel para cambiar de categoría, ↑↓ para seleccionar, Tab para recorrer
riel, lista y detalle, y Enter para enfocar el detalle desplazable.

Biblioteca muestra skills, plugins, MCP, extras y comandos del proyecto.
**Skill** o Espacio pide confirmación antes de activar o desactivar la skill.
**ZIP...** prepara la instalación de un paquete local; **Retirar** prepara su
eliminación. Los plugins gestionados permiten preparar su activación o
desactivación. La instalación no activa el código del plugin: los cambios de
activación requieren reiniciar. No existe una acción de actualización; retira
y prepara una nueva instalación si necesitas cambiar la versión.

Antes de aplicar, la vista muestra el origen, destino, archivos del paquete,
archivos de estado y todos los permisos declarados. Puedes desplazarte por el
plan completo. **Revisado; continuar** abre una confirmación vacía: debes escribir
el token mostrado. Escape cancela sin cambios. La confirmación usa exactamente
el plan preparado; un cambio del destino o su registro invalida la aprobación
y exige preparar otra vez. La instalación usa la copia verificada del ZIP.
Los nombres, manifiestos y comandos se muestran como texto: no abren enlaces
ni ejecutan su contenido.

Memoria distingue Fallos, Reparaciones, Preferencias, Riesgo, Sueño e Índice,
y diferencia una fuente vacía de una no disponible. **Olvidar** elimina sólo el
patrón seleccionado y confirmado; si cambió entre ambas fases, se rechaza.
**Dream** requiere también revisión y token escrito. No hay una acción de fijar
en el contrato actual. Las listas operacionales están acotadas por el bridge
(30 fallos y 30 reparaciones); el índice indica su truncado cuando corresponde.

## CLI no interactiva y automatización

Además de la TUI interactiva, puedes arrancar una sesión concreta con `nexo ui` o
operar los mismos servicios del bridge desde scripts con salida de texto legible
por defecto y JSON versionado (`--json`):

- `nexo ui [--continue | --new | --conversation <id> | --demo]`: las opciones son
  mutuamente excluyentes. `--continue` reabre la última conversación activa o más
  reciente (código 2 si no hay previas); `--demo` activa `NEXO_TUI_DEMO=1`. Banderas
  retiradas como `--resume`, `--session` o `--classic` fallan con código 2 e indican
  su reemplazo.
- `nexo sessions <list|show|new|rename|archive|restore|delete> [--data-root DIR] [--json]`
  (`nexo.sessions/1`): gestiona conversaciones sobre el catálogo y bridge
  compartidos. `delete` pide confirmación escrita en TTY (`borrar <id>`) o
  `--yes` / `--confirm "borrar <id>"` sin terminal interactiva (código 2 si falta).
- `nexo approvals <list|show|approve|reject> [id] [--conversation ID] [--token-stdin] [--data-root DIR] [--json]`
  (`nexo.approvals/1`): lista pendientes, muestra detalle con `diff` unificado (`show`)
  y resuelve decisiones humanas. El token estricto (o `aprobar` en aprobaciones no
  estrictas) **nunca** se acepta por argumentos de línea de comandos (`argv`); entra
  por prompt TTY o `--token-stdin`. Sin TTY ni `--token-stdin`, `approve` falla
  cerrado (código 2) y nunca aprueba por defecto. Stdin exige una decisión explícita.
  El éxito requiere un resultado confirmado del bridge para esa misma operación.
- `nexo missions <list|show|report|resume|cancel> [mission_id] [--conversation ID] [--offset N] [--limit N] [--yes | --confirm "cancelar <id>"] [--data-root DIR] [--json]`
  (`nexo.missions/1`): consulta el catálogo paginado, el detalle con subagentes, el
  informe acotado, reanuda o cancela (con confirmación explícita para `cancel`).
- `nexo exec --conversation <id> "<objetivo>" [--json]` (`nexo.exec/1`): ejecuta un
  turno sin interacción reutilizando la conversación indicada y devolviendo el
  contrato JSON existente.
- `nexo status [--json]`: lee el `RuntimeSnapshot` persistido de la conversación de
  terminal (`cli-default`) o del proyecto actual directamente desde el almacenamiento,
  sin construir el motor, sin refrescar el inventario del repositorio y sin mutar ni
  reconciliar jobs. Al cerrar `nexo ui` con un turno en curso confirmado, el cliente
  envía `shutdown` al bridge y persiste el checkpoint reanudable antes de terminar.

**Protección de bloqueos (leases) y códigos de salida:** las conversaciones
hospedadas por otra instancia o superficie (Desktop u otra TUI) se informan
(`hosted_elsewhere: true`) y **no se roban**: `sessions`, `approvals` y `missions`
terminan con código 4 (`reason: "lease_busy"`), y `exec --conversation` termina con
código 3 (`EXIT_USAGE`, `reason: "lease_busy"`) para conservar la compatibilidad con
los consumidores de `nexo.exec/1`; `exec` no introduce el código 4. Los errores de todos estos comandos se emiten en
`stderr` con el mismo formato (`--json` si fue solicitado). Códigos generales:
`0` completado, `1` fallo operacional o recurso no encontrado/no accionable, `2` error
de uso, bandera retirada, confirmación faltante o token inválido/prohibido (en `exec`,
`2` es `needs_approval` y `3` error de uso), `4` conversación ocupada por lease ajeno.

## Grafo de código

Abre la pantalla con **Ctrl+K → "Grafo de código"**. La vista es textual: nunca
dibuja el grafo completo, pagina el índice de 50 en 50 y muestra el recorte
cuando el bridge acota el resultado. El riel alterna Nodos, Relaciones,
Impacto y Preguntar; **Volver a Ajustes** cierra la pantalla y selecciona
Ajustes.

- **Nodos** (`graph.get`): listado paginado con Ctrl+P/Ctrl+N o los botones
  Anterior/Siguiente; el detalle muestra tipo, líneas, riesgo, cobertura,
  comunidad y descripción del nodo como texto inerte.
- **Relaciones** (`graph.subgraph`): Enter sobre un nodo carga sus vecinos
  (subgrafo acotado por el bridge); la raíz se marca con ▸ y el detalle lista
  las aristas con su tipo.
- **Impacto** (`graph.impact`): la tecla **i** consulta el impacto del nodo
  seleccionado y lo agrupa en cambiados, dependientes directos, riesgo
  transitivo y tests afectados, con recomendación y aviso de truncado.
- **Preguntar** (`graph.ask`): escribe la pregunta y pulsa Enter; la respuesta
  es estructural (sin modelo), se muestra como Markdown inerte y se cancela con
  Escape o **Cancelar espera**. Si hay un nodo seleccionado, la pregunta se
  concreta a ese nodo.
- **Reconstruir...** (`graph.rebuild`): pide confirmación porque relee el
  inventario del proyecto y puede tardar. Muestra el avance por fases
  (relectura, construcción, índice) y **Cancelar espera** descarta el
  resultado tardío; el bridge puede seguir trabajando en segundo plano. Si la
  conversación está ocupada, se rechaza con el motivo.

Sin grafo configurado la vista falla cerrado: explica el motivo (por ejemplo
`graph_not_configured`) y no ofrece acciones dependientes del índice.
