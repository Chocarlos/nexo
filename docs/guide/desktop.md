# Nexo Desktop

🌐 **Español** · [English](desktop.en.md)

Nexo Desktop es la app de escritorio de Nexo: conversaciones, misiones,
aprobaciones y cambios en una sola ventana. Por dentro usa el mismo motor local
que la terminal; nada sale de tu equipo salvo que tú lo autorices.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-home-es-dark.webp">
  <img alt="Pantalla de inicio de Nexo Desktop" src="../assets/screenshots/desktop-home-es-light.webp">
</picture>

<sub>Capturas con datos de ejemplo.</sub>

## Abrir el Desktop

Todavía no hay un instalador público. Hay dos formas de usarlo:

**Desde el código (recomendado hoy).** Con Nexo instalado
([Instalar Nexo](installation.md)), Python 3.10 o superior y Node.js 24:

```powershell
cd desktop
npm ci
npm run dev
```

El extra `desktop` (`pip install -e ".[desktop]"`) solo hace falta para empaquetar
el sidecar (`npm run build:sidecar`). El paquete Desktop incluye Electron y el
sidecar Python.

**Instalador sin firma de Windows.** `npm run dist:unsigned` genera un instalador
en `desktop/release-unsigned/` con su SHA-256. Antes de ejecutarlo, comprueba el
hash; Windows SmartScreen avisará de un editor desconocido. Los pasos están en
[Distribución del Desktop](../desktop-release.md).

## Un recorrido rápido

### Conversaciones

La barra lateral agrupa tus conversaciones por fecha y proyecto. Cada una guarda su
historial, su modo de permisos y sus carpetas de trabajo, y puede seguir
trabajando en segundo plano mientras miras otra.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-conversation-es-dark.webp">
  <img alt="Conversación con un cambio propuesto y su diff" src="../assets/screenshots/desktop-conversation-es-light.webp">
</picture>

Escribe lo que necesitas en el compositor. Debajo del texto eliges:

- **Permisos:** *Preguntar antes*, *Aceptar ediciones* o *Automático* (ver abajo).
- **Modelo y esfuerzo:** qué modelo responde y cuánta profundidad de análisis usa.
- **Adjuntos:** botón `+`, arrastrar y soltar o pegar. Nexo los trata por ID y
  nunca envía la ruta de tus archivos al modelo.

Inicio ofrece el mismo compositor: puedes adjuntar imágenes o archivos y elegir
modelo, esfuerzo y permisos antes del primer mensaje. Al volver a Inicio desde
una conversación con mensajes se prepara un borrador nuevo; el envío conserva
los adjuntos y abre esa misma conversación. La barra de importación desaparece
al terminar; el adjunto permanece disponible para enviarlo o retirarlo.

Para añadir una carpeta, usa `+` → **Añadir carpeta de trabajo** y confirma la
ruta. Para activar las instrucciones, el índice y el grafo, usa el menú de la
aplicación → **Abrir carpeta como proyecto**. Cancelar la confirmación conserva
el alcance anterior. La carpeta técnica de datos de Nexo no puede abrirse como
proyecto.

**Auto** conserva los perfiles locales configurados que estén disponibles. Si
ninguno lo está, puede usar un modelo local descubierto como instalado, sin
cambiar la selección guardada ni habilitar proveedores cloud.

Escribe `/` para ver los comandos disponibles y `@` para mencionar archivos.
Al enviar un comando del catálogo, los adjuntos seleccionados se conservan para
el siguiente mensaje y no se incluyen en la ejecución del comando.
Al seleccionar un archivo se inserta `@"ruta del archivo"` en el borrador;
envía el mensaje para usar su vista previa redactada como contexto del turno.
También puedes escribir `@file:src/app.py` o `@file:"src/mi archivo.py"`.
Las rutas deben permanecer dentro del proyecto activo. Las fuentes sensibles
siguen bloqueadas; una mención no concede permisos. El modelo recibe avisos de
archivos inexistentes, contenido no disponible o recortes por presupuesto.
Este contexto se resuelve de nuevo en cada envío y no se añade al contexto
activo persistente de la conversación.

### Misiones y plan

Para objetivos largos, Nexo trabaja en una misión: planifica, ejecuta pasos y
valida. El panel **Plan** muestra las fases, el progreso y el árbol de ejecución.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-mission-es-dark.webp">
  <img alt="Misión en curso con fases, pasos y árbol de ejecución" src="../assets/screenshots/desktop-mission-es-light.webp">
</picture>

El panel Plan también consulta los resultados registrados de subagentes, los
procesos de esta sesión y los parches que la sesión ha observado. Puedes
actualizar los datos y leer o descargar el resumen Markdown de la misión.
Los datos vacíos y las fuentes no disponibles se muestran por separado; los
estados bloqueado, cancelado o reversión fallida no se presentan como éxito.

Los paneles laterales (**Cambios**, **Terminal**, **Archivos**, **Plan** y
**Capas**) se abren desde la barra superior.

### Bandeja de aprobaciones

Todo lo que espera tu decisión, de cualquier conversación, aparece en la bandeja:
parches, comandos, planes, envíos a la nube y peticiones MCP. Puedes ver los
cambios antes de aprobar.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/screenshots/desktop-inbox-es-dark.webp">
  <img alt="Bandeja de aprobaciones con un parche pendiente" src="../assets/screenshots/desktop-inbox-es-light.webp">
</picture>

Las acciones delicadas (por ejemplo `git commit`) piden que escribas el texto
exacto de confirmación; la app nunca lo rellena por ti.

## Modos de permiso

| Modo | Qué hace |
|---|---|
| **Preguntar antes** | Pide aprobación antes de editar, ejecutar o enviar a la nube. Es el modo por defecto. |
| **Aceptar ediciones** | Edita dentro de tus carpetas de trabajo sin preguntar; comandos, borrados, sobrescrituras y envíos a la nube siguen pidiendo aprobación. |
| **Automático** | Omite aprobaciones ordinarias; conserva los controles obligatorios de aislamiento, política cloud y herramientas MCP externas. Pide una confirmación reforzada al activarlo. Úsalo solo en carpetas de plena confianza. |

El modo se aplica por conversación. Detalles en
[Permisos y seguridad](permissions-and-safety.md).

## Secciones de la app

La barra de iconos de la izquierda da acceso a: **Inicio**, **Bandeja de
aprobaciones**, **Revisión y worktrees**, **Grafo de código**, **Memoria y
conocimiento**, **Biblioteca** (skills, plugins, extras y MCP),
**Observabilidad**, **Diagnóstico**, **Ajustes** y **Cuenta y licencia**.

En **Ajustes** cambias el idioma (español o inglés), el tema (sistema, claro u
oscuro) y la densidad, y gestionas modelos, credenciales, permisos y
actualizaciones. Las claves de proveedores cloud se guardan en
**Ajustes → Modelos y proveedores**: usan DPAPI o un llavero disponible y nunca
se muestran de nuevo. Sin almacén seguro, guardarlas falla salvo opt-in con
`NEXO_ALLOW_FILE_CREDENTIALS=1` al archivo reversible, sin cifrado.

## Atajos de teclado

| Atajo | Acción |
|---|---|
| `Ctrl N` | Nueva conversación |
| `Ctrl B` | Mostrar u ocultar la barra lateral |
| `Ctrl ,` | Abrir Ajustes |
| `Ctrl U` | Adjuntar archivos |
| `Enter` / `Mayús Enter` | Enviar / nueva línea |
| `Esc` | Rechazar la aprobación abierta |
| `Ctrl Mayús D` | Panel de cambios |
| `` Ctrl ` `` | Panel de terminal |
| `Ctrl P` | Panel de archivos |
| `Ctrl Mayús L` | Panel de capas |

En macOS, `Cmd` sustituye a `Ctrl`.

## Lo que todavía no hace

El panel Plan consulta los resultados registrados de subagentes y permite leer
y descargar el reporte disponible de la misión. Esto no implica disponer de
subagentes remotos. Abrir un adjunto con el sistema operativo sigue deshabilitado
hasta tener una forma segura de hacerlo en cada plataforma.

**Para desarrolladores:** compilar, probar y empaquetar el Desktop se explica en
[`desktop/README.md`](../../desktop/README.md).
