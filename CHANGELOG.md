# Changelog

Cambios del producto que se preparan para publicación. Las versiones publicadas
se registrarán con su número y fecha; `Unreleased` no acredita una release.

## [1.0.0] - Candidate (pendiente QA de Ola 4 y tag)

### Added

- Gateway Harness V3 Hito A + Hito B preparado sobre candidato `1.0.0`
  sincronizado entre paquete Python (`nexo.__version__`, `pyproject.toml`) y
  Electron Desktop (`desktop/package.json`): endurecimiento de rutas, archivos,
  hooks, aprobaciones, soberania `I4` de 6 canales, subagentes `P4`, bus
  inter-hilos `P8`, paridad TUI/bridge `P9` (`71` `implemented`, `4` `exempt`),
  capacidades y benchmarking de modelos `I7`, portabilidad `nexo.project_export/1`,
  `LspManager.hover` y correlacion de trazas `I9`, corredor emparejado `I8-prep`,
  diagnostico de RAM/VRAM y presion de recursos en `nexo doctor`, y smoke de
  rueda aislada/rollback Ed25519 (`I10-prep`).

## [Unreleased]

### Added

- Instrucciones de proyecto por subárbol con procedencia y precedencia visibles,
  y banco offline de recuperación con ajuste y evaluación independiente.

- Observaciones largas recuperables por páginas, objetivos de turno durables e
  identidad del prefijo ligada a opciones de Ollama, herramientas y permisos.

- Edición múltiple transaccional con bloques SEARCH/REPLACE, SHA-256 completo
  de la revisión, permisos y hooks del registro nativo. La lectura y la búsqueda
  contextual ofrecen anclas optativas, y el resultado de edición informa el
  tiempo del diagnóstico posterior.
- Política unificada de delegación, autonomía y ejecución de subagentes (`T3.4` / `P4`):
  orquestación contextual del padre (`ParentDelegationPolicy`), ejecución automática de
  exploradores `READ_ONLY` en el loop conversacional (`delegate_subagents`) sobre vistas
  filtradas por lista permitida (`ScopedToolRegistryView`), concurrencia dinámica por olas
  (`WaveSubAgentScheduler`, tope por defecto 3 via `NEXO_SUBAGENT_CONCURRENCY` y máximo 12
  tareas por turno sobre `SharedTurnBudget`), implementadores aislados en staging
  (`run_implementer_in_staging` / `StagedSubAgentProposal`), reconciliación de conflictos y
  aprobación proporcional al riesgo en 4 niveles (`low`, `moderate`, `high`, `prohibited`).

- Recuperación de trabajo interrumpido en la TUI (`NEXO-7d6.13`). La conversación
  activa ofrece reanudar, descartar o decidir más tarde. Antes de reanudar, el
  bridge comprueba el lease, los permisos, el alcance y los archivos del checkpoint.

- Cierre de paridad TUI/bridge (`F8` / `S19`) e integración de `S1` (`NEXO-7d6.9.1`):
  `status` y `shutdown` pasan a `implemented` en `nexo/terminal/parity.py` (71
  operaciones `implemented`, 4 `exempt` aprobadas — `attachment.open`,
  `attachment.reveal`, `attachment.thumbnail`, `search.cancel` — y 0 `planned`
  sobre las 75 operaciones de `desktop-bridge.contract.json`). `nexo status` lee el
  snapshot persistido desde almacenamiento sin construir el motor ni refrescar el
  inventario; `TerminalBridgeClient` consulta `status` al conectar y cierra por
  `shutdown` persistiendo el checkpoint reanudable del turno interrumpido; y
  `MissionConductor` emite en vivo los eventos `approval` de misiones en segundo plano.

- Paleta global `Ctrl+K`: nueve secciones, pantallas auxiliares, acciones
  registradas, botones del contexto y catálogo de comandos por conversación.
  Búsqueda por descripción y palabras clave, navegación por teclado, contenido
  inerte y revalidación de disponibilidad y conversación antes de actuar.

- CLI no interactiva y arranque dirigido de TUI sobre los servicios compartidos del
  bridge: `nexo ui --continue | --new | --conversation <id> | --demo`,
  `nexo sessions` (`nexo.sessions/1`), `nexo approvals` (`nexo.approvals/1`, con
  confirmación humana por TTY o `--token-stdin`, nunca por `argv`), `nexo missions`
  (`nexo.missions/1`) y `nexo exec --conversation <id>` (`nexo.exec/1`). Incluye
  confirmaciones explícitas para acciones destructivas, respeto de leases activos sin
  robar conversaciones, errores homogéneos en `stderr` y guía en español e inglés.

- Pantalla Grafo de código en la TUI (paleta Ctrl+K), en versión texto: nodos
  paginados de 50 en 50 sin dibujar el grafo completo, relaciones como
  subgrafo acotado con raíz marcada, impacto agrupado (dependientes, riesgo
  transitivo, tests) y pregunta estructural respondida como Markdown inerte y
  cancelable. Reconstruir pide confirmación, muestra el avance por fases y
  permite cancelar la espera descartando el resultado tardío. Sin grafo
  configurado la vista falla cerrado con el motivo. `graph.get`, `graph.ask`,
  `graph.impact`, `graph.rebuild` y `graph.subgraph` pasan a implemented en el
  registro de paridad.

- Biblioteca y Memoria en las secciones 6 y 7 de la TUI: catálogos y detalle
  inertes, cambio de skills confirmado, gestión de paquetes en dos fases,
  olvido de patrones y Dream con token humano. La revisión de paquetes expone
  todos los permisos y archivos, conserva un plan inmutable y rechaza cambios
  concurrentes del destino o registro; Desktop conserva y muestra ese plan.

- Actividad (8) y Diagnóstico en la TUI: registro, ejecuciones, egreso, bloqueos
  y métricas; entorno y chequeos doctor/producto con progreso e informe final.
  Mantenimiento con licencia oculta, confirmación escrita del paquete/versión,
  aislamiento por conversación y descarte de respuestas tardías. La espera del
  chequeo se puede abandonar sin afirmar que el runtime lo haya cancelado.

- Pantallas **Modelos** (`F2`, botón de modelo y paleta) y **Ajustes** (sección
  9) de la TUI sobre el bridge, sustituyendo la vista temporal de Ajustes y el
  selector global legado: catálogo por conversación y gestión de perfiles con
  confirmación estricta (`model.list`, `model.set`, `model.action`), gestión de
  credenciales en diálogo aislado y enmascarado sin fugas en chat/eventos/logs/SVG
  (`credentials.list`, `credentials.set`, `credentials.delete`), política de
  nube por proyecto con confirmación tecleada (`cloud.policy.get`,
  `cloud.policy.set`), aislamiento de ejecución con sondeo de detección, bloqueo
  por entorno y confirmación ante reducción de seguridad (`isolation.get`,
  `isolation.set`), paralelismo `1`–`8` (`parallelism.set`), canal de versión con
  confirmación estricta y verificación SHA-256 (`release.channel`), cambio de
  tema en vivo local y lectura de licencia vía `diagnostics.get`.

- Pantalla Revisión (sección 4) de la TUI sobre el bridge: cambios del árbol de
  trabajo agrupados, puntos de restauración con su diff inerte y worktrees con
  su misión. Borrado gobernado de worktrees gestionados con plan del runtime y
  confirmación estricta tecleada (`remove <nombre>`), que se rehúsa ante
  worktrees con cambios conocidos o estado desconocido. `review.get` y
  `review.worktree.remove` pasan a implemented en el registro de paridad.

- Misiones en la TUI: catálogo paginado, detalle, informe Markdown inerte,
  subagentes, reanudación y cancelación confirmada. Procesos comparte la pantalla
  con logs en vivo acotados y suscripciones liberadas al salir o terminar.
  El contexto se actualiza por eventos, sin sondeo periódico. Esc doble y Ctrl+C
  conservan el trabajo de fondo; su tarjeta ofrece cancelar explícitamente.
  La proyección del bridge conserva los estados del job tras cancelar o reiniciar
  y publica los cambios de las misiones reanudadas.

- Inicio y selector de conversaciones de la TUI con búsqueda por título,
  historial Markdown paginado, confirmaciones escritas y respeto del bloqueo
  entre instancias. Modo de respuesta y esfuerzo se guardan por conversación.
- Bandeja TUI con detalle, diff numerado y confirmación estricta. La paleta
  abre los diálogos de permisos y carpeta, las herramientas gobernadas y el
  listado de parches de la conversación.

- Chat TUI con Markdown durante el streaming, pasos plegables y resultados de
  herramientas del bridge. El compositor multilínea incluye historial, chips,
  catálogo de comandos y sugerencias de rutas del directorio principal.

- Adjuntos en el compositor de la TUI. El chip y la paleta abren el panel.
  /attach <ruta> prepara un archivo y el pegado permite confirmar la ruta
  antes de copiar. El lote acompaña al siguiente mensaje aceptado. Se puede
  cancelar la copia, quitar adjuntos y corregir el texto extraído. La TUI
  restringe las fuentes a los directorios autorizados de la conversación.
  Miniaturas, apertura y revelado externo quedan exentos.

- Shell TUI de nueve secciones registrables, cabecera y pie contextual, panel
  reactivo de 34 columnas con superposición/cajón y dock de aprobación persistente.
  Incluye extensiones de paleta y
  compositor, confirmación reutilizable y modo sintético `NEXO_TUI_DEMO=1`.

- Textos completos de las licencias MIT y Apache-2.0, con elección dual para el
  runtime y Desktop e inclusión en los artefactos Python y Electron.
- Guía de contribución, formularios de errores y propuestas, plantilla de pull
  request y asignación de propietarios de código.
- Documentación de los controles de seguridad de Electron y herramienta para
  medir el arranque de la CLI con procesos y perfiles nuevos.
- Aislamiento de ejecución en tres niveles (contenedor, WSL2 con bubblewrap y
  bubblewrap en Linux), con modos `untrusted_only`, `auto` y `strict`, límites de
  recursos, sesiones persistentes opcionales, ajustes en Desktop
  (Ajustes → Ejecución), chequeo en `nexo doctor` y `scripts/smoke_sandbox.py`
  para comprobar que el nivel detectado aísla de verdad.
- Opción «Ejecutar en mi equipo lo que apruebo» (Ajustes → Ejecución o
  `NEXO_SANDBOX_HOST_ON_APPROVAL`, desactivada por defecto): lo que apruebas a mano corre
  en tu equipo aunque haya aislamiento; lo que Nexo ejecuta sin tu aprobación sigue dentro.
- Canal de actualizaciones por GitHub Releases (Diagnóstico → «Canal de
  actualizaciones» y `python -m nexo.updater`): buscas una versión nueva en el
  repositorio `propietario/nombre` que elijas y, si la hay, descargas su
  instalador a la carpeta que eliges, con SHA-256 verificado y aprobación
  escrita. Nexo no ejecuta el instalador, no actualiza en silencio y no usa la
  red por su cuenta (ni al arrancar ni con sondeo); no hay repositorio
  predeterminado. El SHA-256 prueba la integridad del archivo, no la identidad
  del editor: todavía no hay firma de código ni verificación del editor.
- Cliente MCP saliente en Desktop: descubres los servidores de `.mcp.json` y los
  conectas desde Biblioteca (con confirmación escrita; descubrir no arranca nada)
  y apruebas sus llamadas desde la Bandeja, una a una y con confirmación escrita.
  Cerrar la app o desconectar revoca lo pendiente y termina el proceso del servidor.
- Candidato de la Ola 8: matriz visual de Desktop (6 anchos × claro/oscuro × es/en ×
  10 superficies) con axe y contraste medido, sin violaciones graves ni críticas.

### Changed

- `F4` abre Actividad y `F5` abre Diagnóstico. Se retiran las pestañas
  Runtime/Sys/Config, overlays y tarjetas locales, su sondeo, el selector global
  de modelo, los helpers de la vista anterior y el alias `terminal_face_app`.
  La constante compartida `DRAFT_RESET_STAGES` vive en el bridge. Las credenciales
  se guardan mediante `credentials.set` en un diálogo oculto; los valores pegados
  junto a `/keys set` se descartan antes de chat, cola e historial.

- El bridge exige un grant por cambio de carpeta o proyecto también en modo
  Automático y valida el destino al preparar y confirmar la solicitud.

- Cuenta y licencia lee del motor local la edición efectiva, el estado, la expiración
  y el modo de aplicación de la licencia (antes decía que la app no podía leerla); el
  detalle técnico (firma, llaves, `NEXO_LICENSE_ENFORCEMENT`) queda plegado.
- Las compilaciones incluyen la llave pública oficial de licencias (`prod-2026-10-26`)
  y arrancan en modo `enforced`: Free queda limitada a 1 repositorio activo, 1 misión
  de fondo y 3 jobs persistentes. `NEXO_LICENSE_ENFORCEMENT=0` activa el modo `advisory`.
- Bandeja, Observabilidad, Biblioteca, Memoria y la reversión de cambios dicen la
  verdad sobre lo que ofrecen: el filtro MCP remite a la cola persistida, el registro
  histórico ya no se superpone, las acciones de memoria viven dentro de su página y el
  pie de reversión explica el motivo real (sin copia previa, esperando aprobación,
  ya revertido, propuesta sin aplicar). Renombrar una conversación limita el título a
  200 caracteres, y la barra superior dice «Motor local conectado · modelo X».
  Biblioteca explica por qué no hay catálogo (motor no listo, sin conversación,
  cargando, fallo de la petición o bridge sin la vista) en vez de culpar siempre al
  bridge; el resumen de Cuenta y licencia ya no muestra «Ed25519» y el contador de la
  cola persistida de la Bandeja no sobrevive a la conversación que lo informó. Con una
  solicitud en la cola persistida, la lista lateral ya no dice «No hay nada pendiente».
- El arranque del motor y el primer comando de cada conversación ya no sondean WSL2:
  el tier de aislamiento se detecta la primera vez que algo lo necesita (un repositorio
  no confiable, los modos `auto` y `strict`, Diagnóstico o el doctor). Con la distro
  parada, `wsl.exe` bloqueaba entre 3 y 11 s el arranque y la primera orden; un
  repositorio de confianza con el modo por defecto ya no despierta WSL2.
- Los subagentes ejecutan las herramientas reales de su rol y su informe ya no puede
  afirmar acciones que no hicieron.
- El turno y los subagentes disponen de un transporte de herramientas por texto JSON,
  además del nativo. Ollama cambia a texto al rechazar `tools`; se puede forzar con
  `NEXO_TOOL_TRANSPORT=text`. Conserva el registro, los límites y las aprobaciones.
  El manifiesto compacto entra en la estimación del prompt y Ollama recibe `num_ctx`
  desde el perfil, salvo override explícito. La aceptación con DeepSeek sigue pendiente;
  véanse las limitaciones y el procedimiento en [herramientas por texto](docs/text-tools.md).
- El modo Automático omite las aprobaciones ordinarias, no todas: conserva el
  aislamiento obligatorio, la política cloud y las aprobaciones de herramientas MCP
  externas (los textos de Desktop y la documentación lo reflejan).

- Metadata de licencia alineada entre los paquetes Python y Desktop.
- Diagnóstico: licencia, actualizaciones locales del runtime y canal de
  actualizaciones pasan a tarjetas plegables dentro de la columna de la pantalla
  (antes colgaban a todo el ancho). Cada una cuenta en una línea qué hace y
  muestra su estado aunque esté plegada; al abrirla aparecen las instrucciones y
  los controles.
- Conversaciones: «Borrar…» ya no se bloquea para la conversación abierta ni
  para las que están trabajando, en cola o esperando aprobación. El motor
  detiene su trabajo (turno, cola, aprobación pendiente, copias de adjuntos),
  espera hasta 8 s a que pare, pasa la activa a la conversación más reciente (o
  crea una vacía) y solo entonces borra; si algo no para a tiempo no borra nada
  y se puede reintentar. El catálogo conserva sus salvaguardas y el diálogo
  avisa de lo que va a pasar.
- Ajustes → General → Conversaciones: la palabra de confirmación del borrado
  pasa a ser opcional (activada por defecto) y deja de ser el identificador
  completo de 32 caracteres: basta con escribir «borrar».
- Ajustes → Licencia y Ajustes → Actualizaciones dejan de decir que no hay nada
  disponible: explican que se gestionan en Diagnóstico y llevan a su tarjeta ya
  abierta.
- El smoke del instalador valida el manifiesto y los hashes de los archivos
  instalados, ejecuta el flujo empaquetado offline y comprueba la desinstalación.
  El canal unsigned requiere selección explícita.

### Security

- La verificación post-patch ya no ejecuta los tests del repositorio cuando la
  política exige aprobación (`untrusted_repo`, `strict`, `read_only`): devuelve
  `SKIP` con el motivo. Antes los ejecutaba en el equipo sin pedirlo.
- `run_tests` en modo automático ya no se ejecuta en el equipo en un repositorio
  no confiable sin aislamiento real, ni siquiera con llamadas repetidas.
- Los comandos del agente (`run_safe_command`) ya no heredan el entorno completo
  (tokens, claves de API); `run_command` y los diagnósticos reciben el entorno sin
  claves con aspecto de secreto.
- El modo de permisos ya no rebaja una política `confirm_strict` o `deny` a `confirm`.
- El contenedor monta `.git/hooks`, `.git/config` y la carpeta de datos de Nexo en
  solo lectura, y se retira tras un timeout, una cancelación o `/proc stop`.
- El servidor MCP por stdio ya no deja su pipe de protocolo a los subprocesos.
- Lo que viaja a un proveedor cloud (resultados de herramientas y argumentos de sus
  llamadas) se redacta por clave y por patrón antes de salir, y la persistencia ya no
  corrompe los hashes de Skills que impedían reanudar una aprobación cloud con
  herramientas nativas.
- Detener durante la reanudación de una aprobación cloud cancela antes de ejecutar
  ninguna herramienta; el diagnóstico opt-in ya no puede impedir el informe si falla
  la escritura local.

- CLI de aprobaciones confirma la identidad y el resultado de la operación antes de
  informar éxito. Los cambios de nube y aislamiento requieren confirmación de un
  plan de un solo uso tanto en TUI como en Desktop.
- El bridge publica el estado de las credenciales sin fragmentos ni longitud del
  valor. La lista de aprobaciones conserva sus pendientes si una respuesta es inválida.

### Behavior changes

- Con Docker o Podman instalado, un repositorio de confianza ya no corre sus tests
  dentro del contenedor por defecto (modo `untrusted_only`). Para el comportamiento
  anterior usa `NEXO_SANDBOX_MODE=auto`.
- En Windows, lo que lanza `SafeShellRunner` en el equipo intenta correr en un Job Object:
  al terminar el comando se cierran los procesos que haya dejado en segundo plano.
  `RunCommandService` no lo aplica actualmente.
- WSL2 deja de usar `NEXO_WSL2_NET_ISOLATED`: ahora solo cuenta como aislamiento si
  la distro tiene bubblewrap y la sonda lo confirma.
- `nexo status` ya no abre el runtime del proyecto del directorio actual: consulta la
  conversación que usan `nexo run` y `nexo ui` (`cli-default`) y declara en el texto y en
  el JSON (`conversation_id`, `workspace`) qué conversación y carpeta describe. Si esa
  conversación aún no existe, sigue mostrando el runtime del proyecto.
- En la TUI, `Esc` pulsado dos veces seguidas, `Ctrl+C` y `/cancel` (o `/stop`, `/detener`)
  detienen el turno en curso; una segunda pulsación de `Ctrl+C` pide confirmación para
  salir, y `Ctrl+C` ya funciona con el cursor en el prompt. El aviso de los 180 s ya no
  libera la interfaz para lanzar un segundo turno en paralelo: solo avisa.
- El comando `/ui` (vistas de estado de la TUI clásica) se retira. Para el estado usa `/status`,
  para el diagnóstico `/doctor`, para los logs `F4` en la TUI y `nexo ui` para la interfaz. Escribir
  `/ui` responde con ese reemplazo.
- `nexo ui` sin Textual o sin terminal interactiva ya no muestra la TUI clásica de paneles de solo
  lectura (se retira junto con `nexo/tui.py`): explica que hay que instalar `nexo[tui]`, sugiere
  `nexo exec` y termina con código 2 sin construir el motor.
- Se retira el REPL clásico de `nexo run`. Sin daemon/HTTP requiere una terminal interactiva y
  `nexo[tui]`; si faltan, termina con código 2 sin construir el motor. Para conversar usa `nexo ui`;
  para un turno sin interfaz, `nexo exec`. Con `--daemon` o `--http-port`, el proceso es siempre
  headless, incluso con TTY. La recuperación automática de un trabajo interrumpido al arrancar solo
  la hacía el REPL y queda pendiente de alojarse en el bridge (NEXO-7d6.10).
- La TUI cumple contraste AA (4,5:1 en texto y 3:1 en indicadores) en tema claro y oscuro: los
  widgets nativos (campos, selectores, pestañas, botones, pie y barras de desplazamiento) usan la
  paleta de Nexo en lugar de la de Textual, y el estado «ocupado» marca los controles en cursiva
  en vez de atenuarlos al 50 % (Aprobar y Rechazar quedaban por debajo de 2:1). Una prueba mide los
  colores finales de cada widget montado en ambos temas.
- Una conversación solo puede tener un motor vivo a la vez entre Desktop y la terminal (reserva
  del sistema operativo, sin caducidad por reloj): la segunda instancia recibe un error al abrirla
  o al archivar, restaurar o borrar sus datos, y al arrancar la terminal o Desktop abren otra
  conversación si la inicial ya la hospeda la otra (antes Desktop fallaba al arrancar). La recuperación del arranque deja intacto el trabajo con propietario vivo y
  marca como interrumpido el de un proceso caído. Las escrituras del catálogo de conversaciones
  se serializan entre procesos con un lock del sistema operativo. Validado en Windows; POSIX y
  WSL quedan para la matriz de plataformas de la TUI.
- Con el bridge de la terminal (`NEXO_TUI_BRIDGE=1`), `/mission new` y `/resume` avanzan en segundo
  plano: la terminal enciende por defecto el conductor de misiones (Desktop lo sigue teniendo
  apagado) y `NEXO_BRIDGE_MISSION_CONDUCTOR=off` lo apaga. Medido con engine real: sin conductor el
  trabajo quedaba en `queued` con 0 ticks; con él llega a `completed`, se recupera al reiniciar sin
  duplicar ejecuciones y se detiene ante una aprobación pendiente. `Esc` y `Ctrl+C` no detienen un
  trabajo de segundo plano; para eso usa `/cancel`.
- Con el bridge de la terminal (`NEXO_TUI_BRIDGE=1`), las aprobaciones pendientes aparecen como una
  tarjeta en el chat (resumen, riesgo, archivos, diff acotado y egreso) con Aprobar y Rechazar. Se
  recuperan al arrancar y tras cada turno con `approval.list`; la confirmación estricta (y la de MCP)
  exige teclear el token y la tarjeta solo desaparece cuando el bridge lo confirma. Los grants de
  herramientas de otra superficie se muestran sin poder decidirse desde la terminal. La tarjeta se ve
  y se acciona en 120×36, 80×24 y 60×20 (antes desaparecía por debajo de 84 columnas).
- Una herramienta con efectos (editar, escribir, mover, renombrar o borrar archivos, ejecutar comandos) que
  el modo `ask` bloquea en un turno de chat ahora deja una aprobación pendiente en Desktop y en la terminal
  (evento `approval`, Bandeja, `/approve` y `/deny`) con el diff cuando hay preview, y el turno termina en espera de
  aprobación en vez de «ok». Aprobar ejecuta esa llamada una sola vez y solo si ni el modo de permisos ni los
  archivos afectados cambiaron desde la solicitud; si cambiaron, queda bloqueada y hay que pedirla de nuevo.
  La aprobación se consume antes del efecto: un corte ambiguo no se puede reintentar con `/resume`;
  un resultado persistido se recupera sin repetirlo. El resto del lote se descarta y el resultado del
  turno refleja el estado final, también tras aprobar desde el bridge.
  Antes la herramienta se bloqueaba sin dejar nada que aprobar.
