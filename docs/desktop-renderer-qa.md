# QA del renderer empaquetado

🌐 **Español** · [English](desktop-renderer-qa.en.md)

El smoke `scripts/smoke_desktop_packaged.py` verifica la composicion Electron +
sidecar y su apagado reconocido, sin crear una ventana. Para probar tambien el
renderer instalado dentro del ASAR, existe un recorrido nativo separado:

```powershell
node scripts/qa_desktop_renderer.mjs --exe 'ruta/al/paquete/Nexo Desktop.exe' --out 'directorio-nuevo-de-evidencia'
```

Ejecutalo desde un checkout con Node.js 24 y las dependencias de desarrollo de
`desktop/` instaladas. El ejecutable debe ser un paquete nativo de este producto;
el script rechaza un documento distinto del renderer en `app.asar` y no utiliza
`mock.html`. Es un recorrido con ventana real, preparado para un entorno de QA.

## Recorrido y evidencia

Cada ejecucion crea un perfil temporal independiente: datos, licencia, preferencias
y directorios de Chromium. Por defecto no configura proyecto ni invoca un modelo. Desactiva
el fallback cloud y utiliza `/status`, un comando local del runtime.

Comprueba el handshake del sidecar mediante el preload real; muestra y cierra el
asistente inicial; cambia entre tema oscuro y claro usando Ajustes; captura Inicio
y Apariencia; verifica la version compatible del protocolo en Diagnostico; envia
`/status` por el compositor y espera su respuesta visible. Finalmente cierra la
ventana y exige una salida correcta sin terminacion forzada en el apagado.

La automatizacion se conecta a un puerto de depuracion de Chromium en loopback
seleccionado para ese proceso. No modifica el ASAR ni los fuses. El listener
pertenece solo a la instancia de QA y desaparece al cerrar esa app.

El directorio de salida debe ser nuevo. Conserva tres PNG, `qa-report.json` con
checks y hashes, y `electron.log`. Revisa los logs antes de compartirlos: pueden
contener rutas locales. Tambien se conserva el perfil temporal para investigar
fallos; la ruta se imprime al terminar. No es el perfil del usuario.

Los reintentos y timeouts de handshake quedan registrados en el reporte, incluso
si el recorrido finalmente pasa. Una recuperacion exitosa no certifica un arranque
estable. La comprobacion funcional y la evaluacion del arranque deben leerse juntas.

## Mediciones y presupuestos

El reloj de arranque comienza al lanzar el ejecutable, después de preparar el
perfil, calcular su hash y reservar el puerto de QA. El reporte separa renderer
visible, handshake observado e interfaz editable tras cerrar el asistente. Mide
la respuesta visible de `/status` al crear la conversación y en un segundo turno;
es un comando local, no latencia de inferencia.

En reposo captura los procesos descendientes de esta app: RSS agregado y, cuando
el sistema lo ofrece, memoria privada. RSS puede contar páginas compartidas varias
veces y la muestra no es un pico de memoria. No mide consumo con un modelo cargado.

Para aplicar los límites de regresión versionados de Windows x64:

```powershell
node scripts/qa_desktop_renderer.mjs --exe 'ruta/al/paquete/Nexo Desktop.exe' --out 'evidencia-nueva' --budgets desktop/qa/windows-x64-budgets.json
```

Los límites no se recalculan según el resultado. Una medida ausente, un exceso o
un reintento del sidecar producen error. Sin `--budgets` solo se recogen medidas.
La configuración de CI debe invocar este comando sobre su propio paquete; la
existencia del script no acredita una ejecución en CI.

El primer comando de una conversación nueva (`/status` desde Inicio) puede tardar mucho más
que los siguientes. El informe conserva `coldCommandEvents`: los eventos del puente de ese
comando con su marca de tiempo (`t`, en ms de la página) y el nivel y comienzo de los `log` del
sidecar, para ver en qué tramo se pierde el tiempo de una corrida lenta. El recorrido espera a
que el flujo de eventos se aquiete tras cambiar de conversación o de modo antes de escribir:
esa recarga descarta el borrador del compositor.

## Streaming controlado e historial grande

`--fixture-model on` añade un servidor determinista en loopback con el protocolo
de Ollama y configuración exclusiva del perfil temporal. La app usa su adaptador,
runtime y bridge reales. Sin `--ola4 on`, exige una petición de streaming y una
respuesta parcial visible antes de que el servidor termine. Con `--ola4 on`,
comprueba la respuesta final visible del runtime agéntico, sin exigir streaming
parcial ni medir su primer token. Consulta `fixtureModel` y `measurements` en el
reporte para distinguir los recorridos. Ninguno mide inferencia ni calidad de un
modelo real. El servidor se cierra con la sonda.

`--history 10000 --python 'ruta/al/python'` prepara mensajes sintéticos mediante
los stores del producto, solo en un perfil temporal nuevo y marcado. La sonda
exige que el backend restaure todo el dataset antes de probar las ventanas del
virtualizador. Si el backend lo recorta, falla; no sustituye el recorrido por una
inyección directa al store de React. El resultado y la limitación vigente figuran
en el [estado del proyecto](project-status.md).

## Proyecto aislado y guardado con aprobación

`--project on --python 'ruta/al/python'` crea un proyecto sintético en otro
directorio temporal, separado del perfil técnico de Electron. Lo registra con
los stores de scope y catálogo reales. El recorrido reconstruye el grafo,
selecciona un módulo, comprueba su impacto y pregunta por sus dependientes.
«Usar como contexto» debe llegar al borrador revisable sin enviar un turno.
El proyecto temporal se conserva junto con la evidencia para investigar fallos.

`--save-approval on` requiere `--project on` y añade una prueba de mutación sobre
ese archivo de QA: antes de aprobar no debe cambiar; cancelar debe conservar los
bytes y el borrador; aprobar debe escribir el contenido revisado. Un error del
backend hace fallar la sonda y se guarda en `failureAlerts` y una captura. Este
modo no permite editar el repositorio ni los documentos personales del usuario.
La comparación del guardado usa los saltos de línea de la plataforma; antes de
aprobar y después de cancelar se comparan los bytes originales sin normalizar.

## Vistas del runtime, adjuntos y misiones

Los modos siguientes requieren `--project on`. `--runtime-views on` comprueba
Revisión, Memoria, Observabilidad y Biblioteca con sus snapshots reales, cambia
una Skill, verifica su estado al refrescar y restaura la activación. También
ejecuta doctor desde Diagnóstico y conserva los checks devueltos, incluidos sus
avisos; no exige que estén instalados todos los componentes opcionales.

`--attachments on --fixture-model on` introduce un archivo de texto temporal
mediante un arrastre nativo de Chromium al compositor. Recorre el preload, IPC y
staging reales; no acredita el selector de archivos del sistema operativo.
Comprueba extracción, cancelación del borrador, corrección persistente y llegada
del texto corregido al adaptador del modelo, sin modificar el archivo de origen.

`--mission on --fixture-model on` selecciona Autónomo desde la interfaz y
comprueba snapshots durante el turno, evidencia de job/pasos/árbol y proyección
terminal. Registra el resultado real de la misión: una respuesta controlada no
prueba la calidad del razonamiento ni que el objetivo se cumpla. Otra misión se
detiene desde su tarjeta y debe terminar cancelada con el compositor libre. Con las
misiones ya ejecutadas abre Observabilidad, mide por geometría (`observabilityHistory`
en el reporte) que ni el registro de actividad ni la lista de ejecuciones tengan filas
superpuestas entre sí ni con su título y que ninguna tarjeta de la pantalla se solape
con otra (intersección en ambos ejes, porque van en dos columnas), y guarda la captura
exigiendo que la primera ejecución y las primeras filas del registro queden dentro de su
encuadre: el detector automático de layout no vio el solape original.

`--delete on --fixture-model on --ola4 on` borra conversaciones con el sidecar real:
la abierta mientras su turno trabaja (el turno termina cancelado, el directorio
privado desaparece del disco y la ventana queda en otra conversación), una abierta
quieta con la palabra de confirmación apagada en Ajustes → General, y una que no
logra detenerse a tiempo porque el modelo de fixture mantiene la petición abierta:
debe avisar, no borrar nada y dejar reintentar cuando el modelo cae. Es un modelo de
fixture local: no acredita el comportamiento con un modelo real que tarde en emitir
su primer token.

Estos recorridos añaden capturas y auditorías axe. Las suscripciones de QA solo
observan eventos de contrato: no escriben en el store ni fabrican resultados,
aprobaciones o eventos del bridge.

## Aprobaciones, mantenimiento y shell

`--ola4 on --project on --fixture-model on --python 'ruta/al/python'` añade fixtures
persistidos mediante los servicios reales del producto, antes de abrir la app.
Desde la ventana empaquetada comprueba:

- Bandeja: aprobar y rechazar solicitudes MCP sembradas, con riesgo, hash, TTL y
  confirmación escrita. Esto no conecta ni ejecuta un servidor MCP externo.
- Modelos: conexión, descarga contra el servidor local de prueba, benchmark local
  y orden de respaldo. No descarga pesos ni contacta proveedores cloud reales.
- Memoria y plugins: Dream, olvido de un patrón y activar/desactivar un plugin
  instalado por el fixture mediante el instalador real.
- Misiones y worktrees: reanudar y cancelar una misión bloqueada, y borrar un
  worktree sintético verificando su desaparición en disco.
- Mantenimiento: importar/retirar una licencia firmada con una clave efímera y
  aplicar/revertir una actualización offline firmada sobre un runtime de QA
  inactivo. No actualiza Electron ni prueba el canal remoto de GitHub Releases.
- Shell: primera apertura de la paleta con tecleo inmediato, Enter/Escape, cinco
  paneles y persistencia del ancho tras redimensionar por teclado y ratón.

Estos recursos pertenecen al perfil y proyecto temporales; no son la licencia ni
la instalación del usuario. El selector ZIP del sistema operativo solo se recorre
con `NEXO_QA_NATIVE_PICKER=1` y una sesión interactiva donde se seleccione el archivo.
Sin esa opción, el reporte conserva esa limitación y solo acredita la instalación
del fixture y su activación/desactivación desde la UI. Los demás modos opcionales
se solicitan por separado; `--ola4 on` no activa adjuntos, historial ni todos los
recorridos de misiones.

## Cliente MCP externo

`--external-mcp on --project on --python 'ruta/al/python'` prepara una `.mcp.json`
en el proyecto sintético y un servidor stdio Node local en el perfil temporal.
No requiere un modelo ni contacta servicios externos. El proceso de QA usa esa
configuración en lugar de heredar `NEXO_MCP_CONFIG` del lanzador; conserva las
políticas de riesgo y aislamiento del runtime.

Comprueba `/mcp servers` y la Biblioteca nativa sin arrancar el servidor, y la
conexión explícita desde la Biblioteca con la confirmación escrita del SHA-256
revisado. Tras conectar comprueba el discovery y la herramienta anunciada. Pedir
una llamada desde la Biblioteca no debe ejecutarla: la solicitud aparece en la
Bandeja con su contexto y solo se ejecuta, una vez, al aprobarla allí con la
confirmación escrita; rechazarla y repetir una aprobación consumida o revocada
(por `/mcp approve`) no deben ejecutar nada. El recorrido compara estas acciones
con un ledger del proceso real, que guarda solo método/PID y nunca argumentos.
Desconectar revoca la solicitud pendiente y cierra el hijo stdio. Antes de decidir la
primera solicitud guarda la captura de la Bandeja con ella pendiente y el contador
«+ 1 en la cola persistida».

Cierra la app con un servidor conectado: la solicitud pendiente queda revocada, el
hijo termina y, tras reiniciar, no se restaura autoridad ni se arranca el
servidor solo. No prueba código no confiable dentro de un sandbox. El reporte y las
capturas conservan la evidencia de cada paso.

## Ajustes de aislamiento

`--isolation on --project on --python 'ruta/al/python'` recorre los controles de
aislamiento de Ajustes → General con el renderer, preload y sidecar empaquetados.
No requiere un modelo. Lee el tier comunicado por el runtime y cambia el modo y
la sesión; compara las respuestas `isolation.changed` con `isolation.json` del
perfil temporal. Cancelar «Ejecutar en mi equipo lo que apruebo» debe conservar
los bytes; activarlo requiere confirmar la advertencia y desactivarlo restaura
la opción segura. El recorrido usa teclado y puntero sobre los controles reales.

También guarda límites de recursos, exige el aviso de reinicio y comprueba que
el backend rechace una memoria inválida sin sobrescribir las preferencias. Audita
la sección con axe en ambos temas. Cierra limpiamente la app y la vuelve a lanzar
con el mismo perfil: un proceso nativo y un sidecar nuevos deben recuperar los
valores y retirar el aviso de reinicio. Al terminar restaura las preferencias
iniciales del perfil de QA desde la interfaz.

Solo para este modo, el proceso de QA no hereda las variables de sandbox del
entorno del lanzador, para comprobar la carga de lo guardado sin overrides.
El reporte conserva eventos correlacionados, preferencias y los PID del reinicio.
Esta prueba acredita controles, validación y persistencia; no ejecuta código no
confiable ni acredita por sí sola que un tier aísle. Para esa aceptación se usa
`python scripts/smoke_sandbox.py` contra el tier real disponible.

## Accesibilidad automatizada

Ejecuta axe WCAG A/AA en Inicio y Apariencia con ambos temas, Diagnóstico y la
conversación. Las violaciones graves o críticas producen error. El reporte conserva
también las demás violaciones y reglas incompletas que requieren revisión manual.
Usa el modo legacy oficial de axe porque Electron no permite crear su pestaña de
agregación; exige una sola frame para no omitir contenido de otros orígenes. Esto
no acredita una auditoría manual ni todas las superficies del producto.
Antes del análisis espera a que terminen las animaciones finitas, con un límite
de cinco segundos; registra esa espera y conserva todas las reglas de contraste.
Inicio y Apariencia se recorren automáticamente en ambos temas; `--isolation on`
añade la sección de aislamiento en claro y oscuro. Las demás vistas se auditan
en claro; la matriz de anchos, temas e idiomas es un modo aparte (`--matrix on`,
más abajo). El script no compara las capturas con baselines visuales. Un resultado
`passed` puede conservar reglas incompletas: no equivale a una aceptación completa
de accesibilidad.

Las reglas `color-contrast` que axe deja como incompletas (fondo solapado o con
degradado) se resuelven con una medición propia: primero se compone el fondo real
por capas en cinco puntos del texto y se aplica el umbral AA (4,5:1; 3:1 para texto
grande); si hay un elemento pintado encima o un degradado, se mide el contraste de
los píxeles renderizados del elemento (tinta más fuerte frente al color dominante).
El reporte guarda cada nodo en `contrastResolutions` con su método, razón, ratio y
umbral. Un ratio medido bajo el umbral hace fallar la corrida; uno dentro del 12 %
del umbral es `borderline` y se conserva visible (el antialiasing puede ocultar el
color real del trazo). Lo que no se pudo medir queda `unresolved` con su motivo: no
se da por aprobado.

## Matriz visual

`--matrix on --project on` (mejor con `--fixture-model on --ola4 on` para que las
pantallas tengan datos; se ejecuta el último porque cambia tema, idioma y tamaño)
recorre cada sección del riel de navegación con seis anchos de ventana (1366,
1280, 1024, 900, 768 y 390 px), en claro y oscuro y en español e inglés. En cada
combinación mide el desbordamiento horizontal, ejecuta axe (con la medición de
contraste anterior) y guarda una captura `matrix-<idioma>-<tema>-<ancho>x<alto>-<sección>.png`
con su SHA-256 en el reporte. Un desbordamiento horizontal a 900 px o más hace
fallar la corrida. La ventana de Desktop tiene un mínimo de 900 px por decisión de
producto, así que 768 y 390 px son viewports emulados: sus problemas de diseño se
reportan en `matrix.unsupportedLayoutIssues` sin fallar. Las capturas son material
para la auditoría UX independiente; el script no las compara con baselines.

## Capturas del paquete real

Capturas de Windows con perfil nuevo, motor conectado y sin proyecto ni modelo.
La fecha, el artefacto comprobado y los límites de la verificación figuran en el
[estado del proyecto](project-status.md). Los ejemplos visuales del mock usados
en otras guías no se confunden con este recorrido nativo.

![Inicio con tema oscuro](images/desktop-home-dark.png)

![Inicio con tema claro](images/desktop-home-light.png)

![Ajustes de apariencia](images/desktop-settings.png)

## Límites

La evidencia obtenida en Windows x64 no acredita Linux, macOS ni otra arquitectura.
La cobertura depende de las opciones ejecutadas y del paquete identificado por
los hashes del reporte. Disponer de una sonda no acredita haberla ejecutado sobre
el candidato final. Los recorridos opcionales amplían la cobertura descrita arriba.

Requieren aceptación propia los controles gráficos del cliente MCP externo y los
loops de herramientas visibles, la ejecución dentro de un sandbox real, la inferencia con un modelo real, el canal remoto
de actualizaciones, los instaladores finales, la matriz visual y de accesibilidad,
y el rendimiento bajo carga. El reporte distingue medidas de presupuestos
aplicados: sin `--budgets` no se certifican umbrales de arranque ni memoria.

El gate completo del repositorio es `python scripts/test_phases.py full`; esta
sonda no lo ejecuta. Las comprobaciones focalizadas se eligen según el cambio.
