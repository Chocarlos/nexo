# Estado del proyecto

🌐 **Español** · [English](project-status.en.md)

Esta página es la única de la documentación pública que lleva cifras de tests,
cobertura y versiones. Cada cifra tiene fecha y commit; el resto de la
documentación remite aquí para no desactualizarse.

## En una frase

Nexo es un **producto local-first utilizable dentro de fronteras verificadas y en
preparación comercial**, todavía no de disponibilidad general (GA).

## Qué está listo

- Motor local con misiones gobernadas por riesgo, cambios con rollback y
  evidencia auditable.
- CLI `nexo`, terminal unificada (Textual).
- API HTTP local (solo loopback, con token), Console web y dashboard.
- Nexo Desktop (Electron) con interfaz en español e inglés y validaciones locales
  en Windows. La CI define una matriz para Windows, macOS y Linux; su configuración
  no acredita por sí sola aceptación nativa en las tres plataformas.
- Servidor MCP opt-in para editores.
- Adaptadores implementados: Ollama, llama.cpp, OpenAI-compatible y Anthropic.
  La evidencia de proveedor real se limita a pruebas acotadas con Ollama; no
  acredita el flujo completo ni la aceptación real de llama.cpp o proveedores
  cloud. Los smokes cloud siguen pendientes de Carlos (`pending-Carlos`).
- Credenciales cloud con DPAPI o un llavero disponible. Sin almacén seguro,
  guardarlas falla salvo opt-in con `NEXO_ALLOW_FILE_CREDENTIALS=1` al archivo
  reversible, sin cifrado.
- Skills declarativas, extras opcionales y worktrees gobernados.
- `nexo demo` y `nexo product-check` reproducibles y offline.

Todavía falta una matriz pública de aceptación real que cruce plataforma,
arquitectura, tier de aislamiento, proveedor, commit y tipo de prueba; los
resultados parciales no acreditan el candidato final en todos los objetivos.

## Qué falta para una release pública

- **Instalador del Desktop:** existe el canal sin firma (`npm run dist:unsigned`).
  En Windows se verificaron localmente, sobre el candidato de la Ola 8 (`a5b5590a`),
  la instalación, el sidecar sin red, la desinstalación y una actualización con
  rollback (0.0.9 → 0.1.0 → 0.0.9) que conserva datos y licencia del perfil de QA;
  en Linux x64, la construcción y el arranque en WSL2 (ver «Candidato de la Ola 8»).
  Eso no acredita otras plataformas ni la aceptación final: faltan la revisión
  manual de Carlos y la publicación. La firma Authenticode y la notarización de
  macOS quedan para después de 1.0.
- **Actualizaciones:** el updater local verifica checksum, firma y rollback, pero
  no hay un canal de actualizaciones de disponibilidad general.
- **Aislamiento del sistema operativo:** disponible con Docker/Podman y una imagen local,
  bubblewrap en Linux o WSL2 con bubblewrap en Windows. WSL2 sin namespaces
  funcionales no cuenta como aislamiento. Sin un tier utilizable, Nexo lo declara
  y aplica la política de aprobación; los Job Objects solos no aíslan el sistema de archivos.
- **Opt-in y externos:** la nube, GitHub real, la búsqueda web real y el
  licenciamiento de pago siguen siendo opt-in o dependen de una capa externa.
- **Subagentes remotos:** el seam existe pero no hay transporte real.

## Última verificación

### Candidato de la Ola 8 (30-10-2026)

Producto en `a5b5590a` (rama de integración de la Ola 8 sobre `pruebas@20455c75`, la última base
remota). Todo lo siguiente es local: los recorridos de Desktop usan el paquete **sin firma** construido
desde ese commit, un modelo de fixture y licencias efímeras, salvo la aceptación con modelo real que se
indica. No acredita aceptación de uso diario ni publicación; la revisión manual de accesibilidad y de uso
real sigue pendiente de Carlos.

- **Pruebas:** El gate integral (`scripts/test_phases.py full`) corrió sobre `a5b5590a` (1 h 31 min): compileall, Ruff, mypy, Pyright con baseline, arquitectura, cobertura crítica (sentencias 91,47 % ≥ 90 %, ramas 82,99 % ≥ 80 %), construcción sdist/wheel y `git diff --check` pasan. pytest dio 7 591 pasadas, 8 omitidas y 1 862 subpruebas, con **4 fallos** en `tests/integration/test_agent_flow.py`: dependían de que no hubiera un Ollama local en marcha y lo había durante esa corrida. Se hicieron herméticas en `3fe9e43b` (las 4 pasan con y sin un servidor de Ollama falso con otros modelos); el gate completo no se repitió sobre ese commit.
- **Desktop nativo en Windows x64** (ASAR, preload y sidecar reales): el recorrido amplio
  (30 comprobaciones), la matriz visual (6 anchos × claro/oscuro × español/inglés × 10
  superficies, 240 capturas, 0 problemas de layout; axe WCAG A/AA sin violaciones graves ni críticas en
  247 superficies y 115 de 115 contrastes dudosos medidos ≥ AA), los bucles visibles, el
  aislamiento y el cliente MCP externo pasan, sin errores de página ni reintentos del sidecar. Bundle
  inicial: JS 304 324 de 307 200 B gzip y CSS 15 309 de 28 672 B.
- **Arranque y primer comando** (presupuestos versionados): con la distro de WSL2 parada al empezar y el gate de pruebas corriendo en la misma máquina, la interfaz visible a 1,1 s, el handshake `ready` a 3,5 s, la interfaz editable a 3,9 s, 624 MB en reposo (límite 805 MB) y el primer `/status` en 0,5 s (0,2 s el segundo); los presupuestos versionados se cumplen. Es una sola corrida por condición: con la distro en marcha y la máquina más cargada salió `ready` 7,3 s y primer `/status` 1,2 s. Antes de este cambio el motor sondeaba `wsl.exe` al crearse (arranque y primera orden de cada conversación): con la distro parada el arranque tardaba 7–11 s y el primer comando llegó a 12 s; ahora el tier de aislamiento se detecta al primer uso y el sidecar lo resuelve en un hilo (`NEXO_BRIDGE_WARM_ISOLATION=0` lo desactiva).
- **Aceptación con un modelo real** (Ollama `qwen2.5:7b`, CPU, sin GPU; sobre el paquete de `214b0e94`,
  anterior al cambio de los modelos sin herramientas, y no repetida sobre el código final): `/compact` con historial
  sembrado produjo un resumen que conserva objetivo, decisiones y error pendiente (120 s); el subagente
  `architect` ejecutó cuatro herramientas reales (408 s); el sandbox con WSL2 y bubblewrap pasó su parte
  directa (el turno con modelo lo bloqueó correctamente el guard de afirmaciones). La pregunta posterior
  a `/compact` superó el límite de 900 s: en CPU cada llamada al modelo tarda unos 4 minutos. No hay
  aceptación real de nube, llama.cpp ni otros proveedores.
- **Instalador de Windows sin firma:** `Nexo Desktop-0.1.0-x64.exe`, SHA-256 `a8485442109e541badfcf1076b63dbe5e2b7e7cf63372a55cea81915aa9d956c`, verificado
  contra `SHA256SUMS.txt`; instala, prueba el sidecar sin red y desinstala; la actualización real
  0.0.9 → 0.1.0 conserva byte a byte los datos y la licencia del perfil de QA, un instalador corrupto no
  daña la instalación vigente, el rollback restaura el ejecutable anterior exacto y la desinstalación
  deja los datos. Sin firma Authenticode: el hash prueba integridad, no al editor.
- **Linux x64 (WSL2/Ubuntu):** AppImage (`Nexo Desktop-0.1.0-x86_64.AppImage`, SHA-256 `cb796b39dc4dcf29b4bf7f0eb1275fd6fbba36b5294b42a62d95c312a35dfbdb`) y `.deb` (`Nexo Desktop-0.1.0-amd64.deb`, SHA-256 `cf2879f07566da1fad44322af2f97ef49af3c8c6162e423a5842d221cf0d739a`) sin firma, construidos en WSL2 (Ubuntu) desde `a5b5590a`, sin red y con las dependencias de un `node_modules` de lockfile idéntico; los hashes coinciden con `SHA256SUMS.txt`. El árbol desempaquetado, el AppImage y el `.deb` instalado arrancan, prueban el sidecar sin red y salen limpios, y la purga del `.deb` no deja restos en `/opt`. Validado solo en WSL2, no en el runner `ubuntu-latest`.
- **Auditorías independientes** (Codex, un revisor distinto de quien construyó): UX sobre capturas y
  código en cuatro pasadas (la cuarta, focalizada en dos reservas de la tercera, no es una auditoría
  integral nueva) y dos pasadas de claims sobre la documentación y los textos de la interfaz;
  todos los hallazgos P1/P2 se corrigieron. Siguen abiertos dos P3: los metadatos de la Skill incluida no
  están localizados al inglés y Cuenta y licencia muestra filas «Sin dato» cuando no hay licencia.
- **Límites:** instaladores sin firma; Linux solo en WSL2, no en el runner `ubuntu-latest`; macOS y arm64
  fuera del alcance de 1.0; la matriz guarda capturas pero no compara píxeles contra líneas base; los
  smokes cloud siguen pendientes de Carlos (`pending-Carlos`); quien pide el tier de aislamiento (Diagnóstico, Cuenta, el doctor) mientras el sondeo en segundo plano sigue en curso espera a ese mismo sondeo, y ese sondeo despierta la distro de WSL2. El transporte JSON por texto permite solicitar herramientas en el turno y los subagentes cuando el proveedor anuncia que no admite tools; Ollama lo activa también al rechazar tools. Se puede forzar con `NEXO_TOOL_TRANSPORT=text`. El manifiesto se estima en el presupuesto y el perfil fija `num_ctx` en Ollama salvo override explícito. La aceptación real con DeepSeek sigue pendiente; véase [el alcance medido](text-tools.md). Abrir Ajustes → Aislamiento en los primeros ~15 s con la distro de WSL2 fría y la máquina cargada puede mostrar «No se pudo confirmar el ajuste» (la vista espera al sondeo del tier y supera el tiempo de espera del renderer); «Volver a consultar» lo recupera.

### Reconciliación de distribución del 25-10-2026

Base de preparación: `pruebas@0c83bea8`, con la Ola 4 integrada en `8fcaae37`.
La evidencia Windows previa integrada incluye aprobaciones MCP, Modelos,
restauración, Memoria, plugins, reanudar/cancelar misiones y actualización local
con rollback. Usa fixtures y licencias efímeras; no acredita inferencia real ni
aceptación de uso diario. Las cifras anteriores se conservan como historia del
commit indicado, no como fallos todavía abiertos del producto integrado.

En esta preparación se retiró el alias privado `chatbot` (`64443fab`): los
editores deben invocar `python -m nexo.mcp_server`. El README ya incluye capturas
identificadas como datos de ejemplo. La guía de distribución documenta cómo
repetir el sidecar y declara que el wheel no es byte-reproducible.

La CI se separa en runtime, Desktop, preparación manual de release y CodeQL
(`d6d3ba0c`). El contrato de licencia instala su extra y rechaza skips. **No se
ha ejecutado en remoto**: GitHub Actions sigue bloqueado por facturación antes
del primer paso. Los checks locales focalizados no sustituyen runners nativos,
CodeQL remoto ni protección de ramas. Preparar artefactos no los publica.

### Candidato integrado del 23-10-2026 (histórico)

Runtime de `32223ab5`, con las entregas de integración y distribución incorporadas
localmente, incluido `pruebas` en `bd119595`. El paquete se construyó por el wrapper oficial; cada recorrido usa un
perfil y proyecto sintéticos. Se conservan los límites de contexto del modelo.

| Comprobación | Resultado |
|---|---|
| Recorrido nativo Windows x64 | 15 comprobaciones en verde, cierre limpio y cero errores de página |
| Renderer / handshake / UI editable | 1528 / 6432 / 7120 ms desde el lanzamiento |
| Memoria en reposo | RSS agregado: 597245952 bytes; instantánea del árbol, páginas compartidas repetidas, sin modelo cargado |
| `/status` visible | 1703 ms en conversación nueva y 349 ms en el siguiente turno |
| Streaming controlado | Primer texto visible en 1226 ms; adaptador, runtime y bridge reales, sin inferencia de modelo real |
| Presupuestos Windows x64 | Todos en verde; cero timeouts y reintentos |
| Revisión, Memoria, Observabilidad y Biblioteca | Snapshots reales; desactivar una Skill persiste al refrescar y se restaura desde la interfaz |
| Diagnóstico | Doctor real con 25 checks mostrados; conserva los avisos del entorno |
| Guardado aprobado | Cancelar conserva bytes y borrador; aprobar escribe el texto revisado con saltos de línea de la plataforma |
| Adjuntos | Arrastre nativo, extracción, cancelación y corrección persistente; el adaptador recibe el texto corregido y el archivo original permanece intacto |
| Misiones con adjuntos | Proyección en vivo con job, pasos y árbol; resultado `blocked` del caso controlado conservado; Detener termina `cancelled` con compositor libre |
| Axe WCAG A/AA | Cero violaciones en 16 superficies tras estabilizar animaciones finitas; cuatro superficies conservan `color-contrast` incompleto para revisión manual |
| Regresiones con lock sincronizado | 479 passed, 1 skipped, 757 subtests; después del narrowing: 128 passed, 1 skipped, 9 subtests de bridge/jobs/evidencia/plugins/packaging; conjuntos solapados, no se suman |
| Distribución y guardia NSIS | 91 tests y 17 subtests en verde; el smoke rechaza una instalación de usuario preexistente antes de ejecutar instaladores |
| Tipos, bundle y helpers | Typecheck, Mypy y Ruff verdes; Pyright 140 diagnósticos legacy y cero nuevos; JS 290015 / 307200 y CSS 15569 / 28672 bytes gzip; 5 tests Node en verde |

SHA-256 del ASAR:
`d46c95e0883aeecae85a228092595ef7361dc82bc4f2137fc84fa857171b5974`.
SHA-256 del sidecar:
`01f1a7d95d62f0d4d4ba4957abd23d233a82e5aa6df9f1d6c57af85396aa6004`.
El ejecutable Electron puede conservar su hash al cambiar solo el sidecar.

El historial persistido de 10000 mensajes, la revisión manual de accesibilidad,
la matriz nativa y el gate oficial completo siguen pendientes. La inferencia con
un modelo real se difiere con autorización del usuario, porque este equipo no
tiene Ollama ni modelos instalados; no se registra como prueba aprobada. La
revisión visual confirma etiquetas superpuestas en el grafo de tres archivos,
aunque las acciones funcionan; ese defecto sigue abierto. También quedan la lista global de misiones y el canal de
actualización desde Desktop. Las operaciones de extras/plugins/MCP que Biblioteca
presenta como comandos se ejecutan desde la terminal. Estas observaciones locales
no representan un percentil de rendimiento ni el cierre de Nexo 1.0.

### Verificación previa del 23-10-2026

Mismo ejecutable construido desde `66a3e8ce`, con una sonda ampliada. Perfil nuevo
por ejecución, cachés del sistema operativo sin vaciar y servidor de modelo
controlado en loopback. Estas medidas son observaciones locales, no un percentil
de rendimiento ni aceptación multiplataforma.

| Comprobación | Resultado |
|---|---|
| Renderer visible / handshake observado / UI editable | 524 / 2740 / 3157 ms desde lanzar el ejecutable; hash y preparación QA excluidos |
| Memoria en reposo | RSS agregado del árbol de la app: 606019584 bytes; incluye páginas compartidas repetidas y no representa el pico ni un modelo cargado |
| `/status` visible | 948 ms al crear la conversación; 220 ms en el segundo turno |
| Streaming con fixture local | Primer texto visible en 555 ms desde enviar y 205 ms desde el primer chunk; parcial visible antes de terminar el servidor; adaptador Ollama y bridge reales, sin inferencia real |
| Presupuestos Windows x64 | Límites versionados en `desktop/qa/windows-x64-budgets.json`, todos en verde; cero timeouts y reintentos |
| Axe WCAG A/AA | Sin violaciones en las 6 superficies comprobadas; Diagnóstico conserva una regla `color-contrast` incompleta que requiere revisión manual |
| Historial persistido de 10000 mensajes | No aceptado: el store escribe 10000 y restaura 80; la sonda falla expresamente antes de certificar virtualización nativa |
| Grafo y contexto en proyecto sintético | 8 comprobaciones nativas en verde: reconstrucción, selección, impacto real, pregunta y archivo llevado al borrador sin envío; 7 superficies axe sin violaciones graves o críticas |
| Guardado con aprobación | No aceptado: cancelar preserva bytes y borrador, pero aprobar falla porque `write_file` no acepta `confirmation_token`; la UI muestra error y el archivo no cambia |
| Documentación y sonda | 37 passed, 1 skipped, 740 subtests passed; helpers Node: 3 tests en verde; mypy focalizado y Ruff en verde |
| Probes focalizados de archivos y scopes | 75 tests Python y 54 tests UI en verde; no sustituyen el recorrido nativo de guardado que falló |

SECURITY y código de conducta incluyen el contacto privado elegido por el
responsable del proyecto, con versiones en español e inglés. En ese snapshot
quedaban pendientes las misiones, el guardado aprobado y los adjuntos; sus
recorridos posteriores están registrados en el candidato integrado de arriba.

### Candidato local del 22-10-2026

Fuente reconciliada en `66a3e8ce`, Windows, Python 3.12.15 y Node 24.19.0.
Son comprobaciones focalizadas; no representan un gate completo ni el cierre de
Nexo 1.0. Los resultados no se suman a las cifras históricas de abajo.

| Comprobación | Resultado |
|---|---|
| Supervisor, IPC, NDJSON y protocolo Desktop | 132 tests en 6 archivos en verde, incluidos arranque lento del binario, timeout y reinicio sin terminar el proceso sustituto |
| Tipos y build Desktop | `npm run typecheck` y `npm run build` en verde |
| Presupuesto del renderer | `npm run perf` en verde: JS 289006 / 307200 bytes gzip; CSS 17215 / 28672 bytes gzip |
| Documentación, manifiesto público e higiene | 33 passed, 1 skipped y 723 subtests passed |
| Metadatos de wheel y sdist | 1 passed y 2 subtests passed; metadatos y archivos de licencia comparados con `pyproject.toml` |
| Recorrido nativo Windows x64 | Paquete QA construido con `build_desktop_dist.py --dir --unsigned-dev`; ventana real, preload, sidecar, apariencia, diagnóstico, `/status` y cierre limpio: 5 comprobaciones en verde, sin errores de página |
| Cronometraje preliminar de ese recorrido | Ready observado en 7,115 s, incluyendo preparación de la sonda; sin timeouts ni reintentos. El cronometraje desde lanzamiento se separó en la verificación posterior |
| Gate oficial completo del candidato | Pendiente |

Las [capturas del paquete real](desktop-renderer-qa.md) corresponden a este
recorrido. SHA-256 del ejecutable:
`39e56b106ed33bebf93b5cfb16ab50b698b703c79d5a4518ae49869155b2c8bc`.
Es un paquete local de QA sin firma, no una release publicada. Este recorrido no
acredita misiones con modelo, aprobaciones, grafo, actualizaciones, otras
plataformas ni rendimiento bajo carga.

### Referencia histórica del 10-10-2026

Resultados registrados para `a1f3501` (Windows, Python 3.12). No se presentan como
una ejecución completa satisfactoria del gate ni como validación del candidato actual:

| Comprobación | Resultado |
|---|---|
| Gate oficial `python scripts/test_phases.py full` | 10 de 11 pasos; el único rojo fue el formato de un test, corregido y verificado después (`ruff` en verde) |
| Suite Python con cobertura de ramas | 6049 passed, 7 skipped, 1062 subtests, 0 failed |
| Cobertura | 90,81 % de líneas y 81,93 % de ramas (mínimos: 90 % y 80 %) |
| Tipos | mypy en verde; Pyright con 140 diagnósticos heredados y 0 nuevos |
| Arquitectura | sin ciclos nuevos ni hotspots por encima de su techo |
| Desktop | Vitest 1191 tests (91 archivos), typecheck y E2E Playwright + axe (16) en verde; Electron 44.5.1 |
| Paquete Desktop | `dist:dir:dev` construido con fuses de Electron y ASAR integrity verificados |

La CI remota (`.github/workflows/tests.yml`) está configurada para ejecutar el gate completo en Windows
(Python 3.10 y 3.12) y Ubuntu (Python 3.12), regresiones de seguridad en Ubuntu,
el gate del eval harness, el empaquetado y la matriz del Desktop por plataforma
con Node 24. Esta descripción de la configuración no certifica una ejecución
remota satisfactoria para el candidato actual.

## Cómo reproducir

```powershell
python scripts/test_phases.py full      # gate oficial
nexo product-check                      # comprobación del producto local
nexo demo                               # flujo de extremo a extremo offline
```

Ver [testing.md](testing.md) para las fases y lo que comprueba cada una.
