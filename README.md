<p align="center">
  <img src="desktop/assets/brand/nexo-mark.svg" width="96" alt="Logo de Nexo">
</p>

<h1 align="center">Nexo</h1>

<p align="center">
  <strong>Tu agente de desarrollo local-first.</strong><br>
  Entiende tu repositorio, planifica, propone cambios seguros y deja evidencia de todo lo que hace,<br>
  con tu modelo, en tu equipo y bajo tus reglas.
</p>

<p align="center">
  🌐 <strong>Español</strong> · <a href="README.en.md">English</a>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB">
  <img alt="Licencia MIT OR Apache-2.0" src="https://img.shields.io/badge/licencia-MIT%20OR%20Apache--2.0-blue">
  <img alt="Objetivos 1.0: Windows x64 · Linux x64" src="https://img.shields.io/badge/objetivos%201.0-Windows%20x64%20%C2%B7%20Linux%20x64-lightgrey">
  <img alt="Estado: candidato local" src="https://img.shields.io/badge/estado-candidato%20local-orange">
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/desktop-conversation-es-dark.webp">
  <img alt="Nexo Desktop mostrando un cambio propuesto con su diff" src="docs/assets/screenshots/desktop-conversation-es-light.webp">
</picture>
<p align="center"><sub>Nexo Desktop con datos de ejemplo.</sub></p>

## ¿Qué es Nexo?

Nexo es un agente para desarrollo de software que trabaja **en tu máquina**.
Le pides un resultado en lenguaje natural ("arregla este error y deja los tests
pasando") y Nexo inspecciona el repositorio, recupera el contexto que importa,
planifica, ejecuta las acciones permitidas y te pide aprobación antes de hacer
nada delicado. Los parches gestionados se aplican con copia previa y rollback, y cada misión
termina con un reporte verificable.

## Qué puedes hacer con Nexo

- 🔎 **Entender un código base:** arquitectura, dependencias e impacto de un cambio.
- 🛠️ **Corregir y construir:** depura errores, crea módulos con sus tests y aplica
  patches seguros.
- 🧭 **Lanzar misiones largas:** planifica, ejecuta por pasos, valida y repara.
- ✅ **Mantener el control:** apruebas, rechazas o deshaces; nada delicado ocurre
  en silencio.
- 🧩 **Trabajar donde prefieras:** app de escritorio, terminal, Console web, API
  local o tu editor por MCP.
- 🧠 **Recordar tu proyecto:** memoria por proyecto e instrucciones en `NEXO.md`.

## Por qué Nexo

| Local-first | Seguro por defecto | Auditable |
|---|---|---|
| Funciona con modelos locales (Ollama, llama.cpp). La nube es opcional y siempre la autorizas tú. | Tres modos de permiso, aprobaciones estrictas para lo delicado y rollback de parches gestionados. | Cada acción deja evidencia y cada misión, un reporte. Sin telemetría. |

## Estado

> Nexo es utilizable para desarrollo y pilotos controlados, pero **todavía no es
> una versión de disponibilidad general**: aún no hay instalador publicado del
> Desktop. Qué está listo, qué falta y la última verificación:
> [estado del proyecto](docs/project-status.md).

El candidato local de la 1.0 tiene como objetivos Windows x64 y Linux x64; macOS
y otras arquitecturas quedan para después. Los builds Linux y smokes en WSL2 no
acreditan la aceptación completa del candidato final.

El [recorrido del paquete real](docs/desktop-renderer-qa.md) incluye capturas de
Inicio y Ajustes y explica qué flujos se comprobaron con el sidecar conectado.

Las capturas muestran datos de ejemplo del renderer. Para comprobar el paquete
local y sus hashes, consulta la [guía de distribución](docs/desktop-release.md).

## Inicio rápido

Necesitas Python 3.10 o superior. Ollama es opcional: sin él puedes probar la demo
offline.

<details open>
<summary><strong>Windows (PowerShell)</strong></summary>

```powershell
git clone https://github.com/Chocarlos/nexo.git; cd nexo
python -m venv .venv; .venv\Scripts\Activate.ps1
pip install -e .
nexo doctor      # comprueba el entorno
nexo demo        # flujo completo, sin modelo ni red
nexo run         # empieza a trabajar
```

</details>

<details>
<summary><strong>Linux</strong></summary>

```bash
git clone https://github.com/Chocarlos/nexo.git && cd nexo
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
nexo doctor      # comprueba el entorno
nexo demo        # flujo completo, sin modelo ni red
nexo run         # empieza a trabajar
```

</details>

Para usar un modelo local, instala [Ollama](https://ollama.com) y ejecuta
`ollama pull llama3`. Guía completa: [Instalar Nexo](docs/guide/installation.md) ·
[Primeros pasos](docs/guide/getting-started.md).

## Formas de usar Nexo

| Superficie | Cómo empezar | Guía |
|---|---|---|
| 🖥️ **Desktop** | `cd desktop && npm ci && npm run dev` | [Nexo Desktop](docs/guide/desktop.md) |
| ⌨️ **Terminal** | `nexo run` (pantalla completa con el extra `[tui]`) | [Terminal](docs/guide/terminal.md) |
| 🌐 **Console web** | `nexo run --daemon --http-port 7654` → `/console` | [Console y API](docs/guide/console.md) |
| 🔌 **API local** | HTTP en `127.0.0.1` con token | [Console y API](docs/guide/console.md) |
| 🧰 **Editores (MCP)** | `python -m nexo.mcp_server --workspace . --enable` | [Editores](docs/guide/editors.md) |

## Comandos esenciales

Pide las cosas en lenguaje natural; estos comandos te dan el control:

| Comando | Para qué |
|---|---|
| `/status` | Qué está haciendo Nexo y qué espera de ti |
| `/approve` · `/deny` | Aprobar o rechazar la acción pendiente |
| `/cancel` | Cancelar la misión o acción en curso |
| `/permissions` | Ver o cambiar el modo de permisos |
| `/effort high` | Más profundidad en el siguiente turno |
| `/model` | Ver o cambiar el modelo |
| `/doctor` | Diagnóstico del sistema |
| `/dream-status` | Estado de la consolidación de memoria |

Todos los comandos: [referencia de comandos](docs/guide/commands.md).

## Seguridad en 30 segundos

- **Preguntar antes** (por defecto): lee libremente; pide aprobación para editar,
  ejecutar o enviar a la nube.
- **Aceptar ediciones:** edita en tus carpetas de trabajo; lo demás sigue
  preguntando.
- **Automático:** omite aprobaciones ordinarias; conserva los controles
  obligatorios de aislamiento, política cloud y herramientas MCP externas.
  Requiere una confirmación reforzada.

Salvo en Automático, borrar archivos, `git push`, tocar credenciales o workflows
siempre pide aprobación, y lo más delicado exige que escribas un texto de
confirmación exacto.
Más en [Permisos y seguridad](docs/guide/permissions-and-safety.md).

## Documentación

| Para usuarios | Para desarrolladores |
|---|---|
| [Instalar Nexo](docs/guide/installation.md) | [Arquitectura](docs/architecture.md) |
| [Primeros pasos](docs/guide/getting-started.md) | [Configuración y variables de entorno](docs/configuration.md) |
| [Nexo Desktop](docs/guide/desktop.md) | [Contrato de la API HTTP](docs/contracts/local-http.md) |
| [Modelos](docs/guide/models.md) | [Modelo de seguridad](docs/security-model.md) |
| [Datos y privacidad](docs/guide/data-and-privacy.md) | [Testing y CI](docs/testing.md) |
| [Solución de problemas](docs/guide/troubleshooting.md) | [Baseline de arquitectura (`architecture-baseline.md`)](docs/contracts/architecture-baseline.md) |
| [Todas las guías →](docs/README.md) | [Toda la referencia técnica →](docs/README.md#referencia-técnica) |

## Contribuir

Las instrucciones para preparar el entorno, ejecutar el gate de calidad y
mantener la documentación en los dos idiomas están en
[CONTRIBUTING.md](CONTRIBUTING.md).

## Licencia

El código de Nexo se distribuye bajo **MIT OR Apache-2.0**, a tu elección
([LICENSE-MIT](LICENSE-MIT) · [LICENSE-APACHE](LICENSE-APACHE)). Las ediciones de
uso del producto (Free y de pago) se explican en
[Licencia de uso](docs/guide/licensing.md).
