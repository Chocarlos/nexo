# Install Nexo

🌐 [Español](installation.md) · **English**

Nexo is not published on PyPI yet and has no signed installer: it is installed
from source. It takes a few minutes.

## Requirements

- **Python 3.10 or later** (3.12 recommended).
- **Git**, to clone the repository.
- **A local model (recommended):** [Ollama](https://ollama.com) is the simplest
  path. Without a model, Nexo still starts and you can try the offline demo.
- **For the Desktop:** Node.js 24 as well.

The local 1.0 release candidate targets Windows x64 and Linux x64; macOS and
other architectures follow later. Windows is the primary platform (credentials
with DPAPI, PowerShell examples). Linux builds and WSL2 smokes do not establish
full acceptance of the final candidate. Some system features use declared
alternatives (for example, the credential store).

## 1. Clone and install

**Windows (PowerShell)**

```powershell
git clone https://github.com/Chocarlos/nexo.git
cd nexo
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

**Linux and macOS**

```bash
git clone https://github.com/Chocarlos/nexo.git
cd nexo
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

This makes the `nexo` command available while the virtual environment is active.
If the terminal cannot find it, `python -m nexo.cli <command>` does the same from the
repository root.

## 2. Check that everything is fine

```powershell
nexo doctor
```

`doctor` checks Python, the environment, permissions, Ollama, models, the license
and the configuration. Each line starts with `[OK]`, `[!]` (warning), `[x]`
(failure) or `[-]` (optional). It returns exit code `0` when there are no
critical failures: Ollama being off is only an optional warning.

## 3. Prepare a local model (optional but recommended)

1. Install Ollama from [ollama.com](https://ollama.com) and keep it running.
2. Download the models used by the default configuration (or change them, see
   [Models](models.en.md)):

   ```powershell
   ollama pull llama3
   ollama pull deepseek-coder-v2:16b
   ```

3. Run `nexo doctor` again: the Ollama backends should show up as `OK`.

## Optional extras

The core only depends on `requests`, `PyYAML` and `pathspec`. Everything else is
installed when you need it:

| Extra | Install | What for |
|---|---|---|
| `tui` | `pip install -e ".[tui]"` | Full-screen terminal face with Textual |
| `semantic` | `pip install -e ".[semantic]"` | Semantic retrieval with embeddings, requires Python 3.11 or later |
| `keyring` | `pip install -e ".[keyring]"` | Store credentials in the Linux/macOS keyring |
| `license` | `pip install -e ".[license]"` | Verify signed commercial licenses |
| `desktop` | `pip install -e ".[desktop]"` | Build the Desktop sidecar |
| `dev` | `pip install -e ".[dev]" -c constraints-ci.txt` | Development tools with CI versions |

Without the `semantic` extra and on Python 3.10, Nexo uses offline hash-based
retrieval. The core supports Python 3.10.

## Nexo Desktop

The Desktop runs from this same checkout:

```powershell
cd desktop
npm ci
npm run dev
```

The `desktop` extra (`pip install -e ".[desktop]"`) is only needed to package
the sidecar (`npm run build:sidecar`). More details in the [Desktop guide](desktop.en.md).

## Install as an isolated package (advanced)

To check the installable package, not just the editable mode:

```powershell
pip install -e ".[dev]" -c constraints-ci.txt
python -m build --no-isolation
pipx install --force .\dist\nexo_agent-1.0.0-py3-none-any.whl
nexo --version
nexo doctor --json
```

From a wheel, `nexo product-check` cannot verify the Desktop (the wheel does not
include its sources) and may end with a warning.

## Update

From the checkout: `git pull` and run `pip install -e .` again. The `nexo update`
command applies verified local release packages (checksum, signature and
rollback); its usage is in [update-contract.en.md](../update-contract.en.md).

## Uninstall

1. `pip uninstall nexo-agent` (or delete the `.venv` folder).
2. If you also want to delete the data, remove the `.nexo_data/` folder from your
   projects and Nexo's native data folder (see
   [Data and privacy](data-and-privacy.en.md)).

**Next step:** [Getting started](getting-started.en.md).
