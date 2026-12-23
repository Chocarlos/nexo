# Command plugins

🌐 [Español](plugins.md) · **English**

Plugins add your own `/` commands to Nexo. They are **Python code that runs inside
the Nexo process**, so they are disabled by default and only load after an
explicit decision.

## How they load

- **Built-in plugins:** always loaded.
- **Explicit classes:** `NEXO_COMMAND_PLUGINS` accepts a comma-separated list of
  `module:Class`.
- **Workspace plugins:** the project's `nexo_plugins/` folder (or the legacy
  `chatbot_plugins/`) is only scanned with `NEXO_ENABLE_WORKSPACE_PLUGINS=1`.
  Packages or paths that escape that folder are not loaded.

The local catalog (`/plugins` or `GET /plugins`) inspects the manifests
statically, reports digests and quarantine, and **does not execute** the module.

## Manifest

An external plugin must declare a valid `MANIFEST` before it loads:

```python
from nexo.commands.base import CommandPlugin, CommandResult

MANIFEST = {
    "name": "echo",
    "version": "1.0.0",
    "description": "Comando de prueba",
    "author": "equipo",
    "commands": ["/echo"],
    "requires": [],
}


class EchoPlugin(CommandPlugin):
    def handle(self, user_input, context):
        if user_input.startswith("/echo "):
            return CommandResult(handled=True, user_message=user_input[6:])
        return CommandResult(handled=False)
```

- If a plugin fails to import or instantiate, declares an invalid `MANIFEST` or
  collides with reserved commands, it is quarantined for the session and
  `/doctor` shows the diagnosis.
- External plugins without a `MANIFEST`, with an empty `name` or without commands
  are skipped with a warning in the log.

## Trust boundary

An external plugin runs with `compile` + `exec` inside the process, **without a
sandbox**. That is why:

- It is disabled by default and confined to `nexo_plugins/`.
- Enable it only in repositories whose code you know and have audited.
- As an extra control, set `NEXO_PLUGIN_ALLOWLIST` to the `sha256` digests of the
  allowed code (comma-separated; accepts `digest` or `name:digest`). With the
  allowlist active **only** the listed plugins run, and any change to the file
  (a different digest) is quarantined until approved again.

Declarative Skills are another way to extend Nexo that does **not** execute code;
see [skills.en.md](skills.en.md).
