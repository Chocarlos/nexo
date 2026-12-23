# Instalar Nexo

🌐 **Español** · [English](installation.en.md)

Nexo todavía no está publicado en PyPI ni tiene un instalador firmado: se instala
desde el código fuente. Son unos minutos.

## Requisitos

- **Python 3.10 o superior** (3.12 recomendado).
- **Git**, para clonar el repositorio.
- **Un modelo local (recomendado):** [Ollama](https://ollama.com) es el camino más
  simple. Sin modelo, Nexo arranca igual y puedes probar la demo offline.
- **Para el Desktop:** además Node.js 24.

El candidato local de la 1.0 tiene como objetivos Windows x64 y Linux x64; macOS
y otras arquitecturas quedan para después. Windows es la plataforma principal
(credenciales con DPAPI, ejemplos en PowerShell). Los builds Linux y smokes en
WSL2 no acreditan la aceptación completa del candidato final. Algunas funciones
usan alternativas declaradas (por ejemplo, el almacén de credenciales).

## 1. Clonar e instalar

**Windows (PowerShell)**

```powershell
git clone https://github.com/Chocarlos/nexo.git
cd nexo
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

**Linux y macOS**

```bash
git clone https://github.com/Chocarlos/nexo.git
cd nexo
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Esto deja disponible el comando `nexo` mientras el entorno virtual esté activo. Si
la terminal no lo encuentra, `python -m nexo.cli <comando>` hace lo mismo desde la raíz
del repositorio.

## 2. Comprobar que todo está bien

```powershell
nexo doctor
```

`doctor` revisa Python, el entorno, permisos, Ollama, modelos, licencia y
configuración. Cada línea empieza por `[OK]`, `[!]` (aviso), `[x]` (fallo) o
`[-]` (opcional). Devuelve código `0` si no hay fallos críticos: que Ollama esté
apagado es solo un aviso opcional.

## 3. Preparar un modelo local (opcional pero recomendado)

1. Instala Ollama desde [ollama.com](https://ollama.com) y déjalo en marcha.
2. Descarga los modelos que usa la configuración por defecto (o cámbialos, ver
   [Modelos](models.md)):

   ```powershell
   ollama pull llama3
   ollama pull deepseek-coder-v2:16b
   ```

3. Vuelve a ejecutar `nexo doctor`: los backends de Ollama deben aparecer como `OK`.

## Extras opcionales

El núcleo solo depende de `requests`, `PyYAML` y `pathspec`. Lo demás se instala
cuando lo necesites:

| Extra | Instalar | Para qué |
|---|---|---|
| `tui` | `pip install -e ".[tui]"` | Cara de terminal a pantalla completa con Textual |
| `semantic` | `pip install -e ".[semantic]"` | Recuperación semántica con embeddings, requiere Python 3.11 o posterior |
| `keyring` | `pip install -e ".[keyring]"` | Guardar credenciales en el llavero de Linux/macOS |
| `license` | `pip install -e ".[license]"` | Verificar licencias comerciales firmadas |
| `desktop` | `pip install -e ".[desktop]"` | Construir el sidecar del Desktop |
| `dev` | `pip install -e ".[dev]" -c constraints-ci.txt` | Herramientas de desarrollo con las versiones de la CI |

Sin el extra `semantic` y en Python 3.10, Nexo usa recuperación offline basada
en hashes. El núcleo es compatible con Python 3.10.

## Nexo Desktop

El Desktop se ejecuta desde este mismo checkout:

```powershell
cd desktop
npm ci
npm run dev
```

El extra `desktop` (`pip install -e ".[desktop]"`) solo hace falta para empaquetar
el sidecar (`npm run build:sidecar`). Más detalles en la [guía del Desktop](desktop.md).

## Instalar como paquete aislado (avanzado)

Para comprobar el paquete instalable, no solo el modo editable:

```powershell
pip install -e ".[dev]" -c constraints-ci.txt
python -m build --no-isolation
pipx install --force .\dist\nexo_agent-1.0.0-py3-none-any.whl
nexo --version
nexo doctor --json
```

Desde un wheel, `nexo product-check` no puede verificar el Desktop (no incluye sus
fuentes) y puede terminar con un aviso.

## Actualizar

Desde el checkout: `git pull` y vuelve a ejecutar `pip install -e .`. El comando
`nexo update` aplica paquetes de release locales verificados (checksum, firma y
rollback); su uso está en [update-contract.md](../update-contract.md).

## Desinstalar

1. `pip uninstall nexo-agent` (o borra la carpeta `.venv`).
2. Si quieres borrar también los datos, elimina la carpeta `.nexo_data/` de tus
   proyectos y la carpeta de datos nativa de Nexo (ver
   [Datos y privacidad](data-and-privacy.md)).

**Siguiente paso:** [Primeros pasos](getting-started.md).
