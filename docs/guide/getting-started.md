# Primeros pasos

🌐 **Español** · [English](getting-started.en.md)

Esta guía te lleva de cero a tu primera tarea con Nexo en unos diez minutos.
Necesitas tenerlo instalado ([Instalar Nexo](installation.md)).

## 1. Prueba la demo (sin modelo ni red)

```powershell
nexo demo
```

La demo crea un proyecto de ejemplo, adjunta contexto, propone un cambio seguro,
simula tu aprobación y aplica el patch. Termina con un reporte como este:

```text
# Nexo Demo
- Status: **ok**
- Decision: `approve`
## Flow
- mission_created:job_...
- context_attached:ctx_...
- diff_proposed:app.py
- approval_decision:approve
- patch_applied:app.py
```

Prueba también `nexo demo --decision reject`: el cambio se descarta. No necesita
Ollama, Docker ni conexión.

## 2. Abre Nexo en tu proyecto

Ve a la carpeta de tu proyecto y arranca la terminal de Nexo:

```powershell
cd C:\ruta\a\mi-proyecto
nexo run
```

Con el extra `[tui]` instalado y una terminal real verás la cara de terminal a
pantalla completa; sin ellos, `nexo run` te explica qué instalar y puedes usar
`nexo exec` para un turno sin interfaz. Si prefieres una app de escritorio,
usa el [Desktop](desktop.md).

## 3. Pide las cosas en lenguaje natural

No necesitas comandos para trabajar: describe el resultado que quieres y Nexo
decide si leer archivos, buscar, ejecutar tests o preparar cambios.

```text
Explícame la arquitectura de este proyecto.
Arregla este traceback y valida el resultado.
Crea un módulo de healthcheck con sus tests.
Revisa los riesgos de seguridad del instalador.
```

Nexo infiere el modo de trabajo de tu intención: "arregla este error" activa la
depuración, "revisa riesgos" la revisión, "explícame" la explicación.

## 4. Aprueba o rechaza los cambios

Por defecto, cada conversación empieza en modo **Preguntar antes** (`ask`): Nexo
lee y busca libremente, pero pide tu aprobación antes de editar archivos, ejecutar
comandos o enviar algo a la nube.

- `/approve` aprueba la acción pendiente.
- `/deny` la rechaza.
- `/cancel` descarta la misión o acción en curso.

Las acciones delicadas (por ejemplo `git push` o borrar archivos) piden además que
escribas un texto exacto de confirmación. Más detalles en
[Permisos y seguridad](permissions-and-safety.md).

## 5. Comandos que conviene conocer

| Comando | Para qué |
|---|---|
| `/status` | Qué está haciendo Nexo ahora y qué espera de ti |
| `/help` | Lista de comandos disponibles |
| `/effort high` | Más profundidad de análisis en el siguiente turno |
| `/model` | Ver o cambiar el modelo |
| `/permissions` | Ver o cambiar el modo de permisos de la conversación |
| `/web` | Ver o cambiar el permiso de red de la conversación (apagado por defecto) |
| `/doctor` | Diagnóstico del sistema |

La lista completa está en la [referencia de comandos](commands.md).

## 6. Dale instrucciones a Nexo sobre tu proyecto

```powershell
nexo init
```

Crea un `NEXO.md` en la raíz del proyecto (sin sobrescribir uno existente). Escribe
ahí tus reglas: convenciones, cómo correr los tests, qué no tocar. Nexo lo lee en
cada sesión. Si no hay `NEXO.md`, usa `AGENTS.md`, `CLAUDE.md`, `CODEX.md` o
`README.md`, en ese orden.

Puedes colocar otro archivo de instrucciones dentro de un subárbol. Para una
tarea que menciona `@file:src/pagos/calculo.py`, Nexo carga las capas aplicables
desde la raíz hasta `src/pagos`. Cada capa muestra la ruta, el ámbito, la
prioridad, una huella y su fecha de modificación. Las menciones explícitas
delimitan el alcance cuando hay archivos con el mismo nombre en carpetas
hermanas. Las capas complementan las reglas generales dentro de su directorio
y operan bajo los permisos del runtime.

## 7. Misiones largas

Para objetivos de varios pasos, crea una misión:

```text
/mission new Sube la cobertura del módulo de pagos al 90 %
/status
/mission diff <id>
/mission report <id>
```

La misión planifica, ejecuta pasos, pide aprobación cuando toca y deja un reporte
con la evidencia. También puedes seguirla desde la [Console web](console.md) o el
Desktop.

## ¿Algo no funciona?

Empieza por `nexo doctor` y la guía de [Solución de problemas](troubleshooting.md).
