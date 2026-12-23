# Plugins de comandos

🌐 **Español** · [English](plugins.en.md)

Los plugins añaden comandos `/` propios a Nexo. Son **código Python que se ejecuta
dentro del proceso de Nexo**, así que vienen desactivados por defecto y solo se
cargan con una decisión explícita.

## Cómo se cargan

- **Plugins internos:** se cargan siempre.
- **Clases explícitas:** `NEXO_COMMAND_PLUGINS` acepta una lista separada por
  comas de `modulo:Clase`.
- **Plugins de workspace:** la carpeta `nexo_plugins/` del proyecto (o la heredada
  `chatbot_plugins/`) solo se escanea con `NEXO_ENABLE_WORKSPACE_PLUGINS=1`. No se
  cargan paquetes ni rutas que salgan de esa carpeta.

El catálogo local (`/plugins` o `GET /plugins`) inspecciona los manifiestos de
forma estática, informa digests y cuarentena, y **no ejecuta** el módulo.

## Manifiesto

Un plugin externo debe declarar un `MANIFEST` válido antes de cargarse:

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

- Si un plugin falla al importar o instanciarse, declara un `MANIFEST` inválido o
  choca con comandos reservados, queda en cuarentena durante la sesión y
  `/doctor` muestra el diagnóstico.
- Los plugins externos sin `MANIFEST`, con `name` vacío o sin comandos se omiten
  con una advertencia en el log.

## Frontera de confianza

Un plugin externo se ejecuta con `compile` + `exec` dentro del proceso, **sin
sandbox**. Por eso:

- Está desactivado por defecto y confinado a `nexo_plugins/`.
- Actívalo solo en repositorios cuyo código conozcas y hayas auditado.
- Como control adicional, define `NEXO_PLUGIN_ALLOWLIST` con los digests `sha256`
  del código permitido (separados por comas; acepta `digest` o `nombre:digest`).
  Con la allowlist activa **solo** se ejecutan los plugins listados, y cualquier
  cambio del archivo (otro digest) queda en cuarentena hasta volver a aprobarlo.

Las Skills declarativas son otra forma de extender a Nexo que **no** ejecuta
código; ver [skills.md](skills.md).
