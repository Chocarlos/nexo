# Cliente MCP stdio

🌐 **Español** · [English](mcp-client.en.md)

El modulo `nexo.mcp_client` proporciona transporte stdio JSON-RPC para servidores MCP locales
configurados por el usuario. El cliente negocia el protocolo `2025-06-18`, descubre herramientas
con `tools/list` (incluida la paginacion) y limita el tamano de los mensajes y el tiempo de espera.

## Configuracion

Guarda la configuracion en `.mcp.json` en el directorio del proyecto:

```json
{
  "mcpServers": {
    "workspace-tools": {
      "command": "python",
      "args": ["-u", "tools/mcp_server.py"],
      "disabled": true,
      "timeout_seconds": 10,
      "max_message_bytes": 1048576,
      "env": {
        "SERVICE_TOKEN": "${WORKSPACE_MCP_TOKEN}",
        "API_KEY": {"credentialRef": "mcp.workspace-tools.api-key"}
      }
    }
  }
}
```

Los servidores quedan deshabilitados si se omite `disabled`; iniciar uno requiere habilitarlo
expresamente con `"disabled": false`. El archivo no admite secretos en texto plano. Las variables
de entorno solo pueden referenciarse como `${VARIABLE}` y las credenciales guardadas como
`{"credentialRef":"nombre"}`. Los valores se resuelven al iniciar el proceso y no se guardan en
la configuracion.

Para usar un archivo de usuario, establece `NEXO_MCP_CONFIG` con su ruta antes de iniciar Nexo.
Las rutas relativas de los argumentos del servidor se resuelven desde el directorio del archivo
de configuracion. No se inicia ningun servidor al abrir el proyecto ni al listar la configuracion.

## Uso desde Nexo

En Desktop, abre **Biblioteca > MCP > Servidores externos para Nexo**. La lista
no inicia procesos. Revisa el comando y el SHA-256 de la configuracion y usa
**Conectar**; la confirmacion escrita inicia el proceso con los permisos de tu
usuario. Si la configuracion cambia antes de conectar, Nexo rechaza la solicitud
y pide actualizar la Biblioteca. Las referencias a credenciales se resuelven al
conectar; el hash identifica la configuracion, no acredita autoria ni aislamiento.

Nexo guarda la huella del conjunto de descriptores que descubre en la primera
conexión. Incluye los esquemas de entrada y salida y las anotaciones del servidor.
Antes de despachar una herramienta, vuelve a pedir los descriptores y compara
la huella. Si cambia, desconecta y vuelve a conectar para obtener una huella
pendiente. Revisa los descriptores con `/mcp review-descriptors <servidor> [pagina]`
y confirma mediante `/mcp approve-descriptors
<servidor> <huella>`. La confirmación renueva la huella del proyecto y cada
llamada sigue requiriendo su aprobación en Bandeja. La huella verifica el
descriptor publicado por el servidor.

**Biblioteca > Hooks** muestra el estado, SHA-256, fase, autorización y último
resultado del registro del proyecto. Usa `/hooks` para registrar, aprobar o
revocar. Un hook previo con política `block` puede impedir un despacho MCP.

Una vez conectado, puedes elegir una herramienta e introducir un objeto JSON.
Los argumentos quedan en la conversacion. Revisa la solicitud en la **Bandeja**:
aprobar ejecuta una sola vez el payload retenido en memoria por su conversacion
propietaria; rechazar no ejecuta la herramienta. El resultado se muestra en la
Bandeja y se publica como resultado de herramienta en la conversacion. Un grant
no sirve para otro payload, otra conversacion ni despues de desconectar. Tras
reiniciar, repite la llamada: un archivo pendiente sin su payload en memoria no
autoriza una ejecucion. **Desconectar** cierra el proceso y revoca sus solicitudes.
Se admiten hasta 64 conexiones simultaneas; la Biblioteca muestra hasta 60
herramientas por servidor y `/tools` permite consultar el catalogo completo.

Con un servidor habilitado en el archivo, el host inicia la conexion expresamente:

```text
/mcp servers
/mcp connect workspace-tools
/tools
/mcp call mcp_workspace_tools_echo_message {"text":"hola"}
/mcp approvals
/mcp approve <approval_id>
/mcp disconnect workspace-tools
```

`/tools` muestra las herramientas conectadas como externas. Usa el nombre publicado por el
registro: los caracteres no admitidos del nombre original se normalizan. `/mcp call` solicita
aprobacion y todavia no ejecuta el servidor. `/mcp approvals` muestra el nombre y los argumentos
redactados; `/mcp approve` ejecuta el payload original una vez. `/mcp deny <approval_id>` lo
descarta. `/mcp disconnect` sin argumento cierra todas las conexiones y revoca sus pendientes.

Las definiciones nativas conservan el JSON Schema normalizado del servidor. Anunciar una tool
no concede permiso para ejecutarla: el riesgo sigue siendo conservador y el grant del host es
obligatorio. Los modos de solo lectura y las restricciones de una Skill activa tambien se
comprueban antes de solicitar y consumir el grant.

`command` y `args` se pasan como argumentos separados con `shell=False`; no se interpretan como
una linea de shell. El proceso recibe pipes independientes para stdin, stdout y stderr, un entorno
filtrado y un grupo de procesos que se cierra al terminar. No escribas logs ni mensajes que no sean
JSON-RPC en stdout del servidor: usa stderr para el diagnostico.

El archivo admite hasta 64 servidores; cada servidor admite hasta 128 argumentos, 64 variables
de entorno, un timeout de 0.1 a 300 segundos y mensajes de 1 KiB a 4 MiB. Solo se heredan variables
basicas de ejecucion (por ejemplo `PATH` y `SYSTEMROOT`); el resto debe declararse mediante una
referencia.

## Registro y aprobaciones

`McpClientManager` es propietario de los procesos y debe cerrarse al acabar el uso. La capa
`McpExternalToolRegistry` agrega las herramientas descubiertas sobre un `AgentToolRegistry` local.
Si un descriptor de un servidor no cumple el schema admitido, no se conserva ningun registro
parcial de ese servidor.

Las herramientas externas se consideran de riesgo alto por defecto: requieren aprobacion del host,
no se autoaprueban y no se exponen por HTTP. `execute()` solo crea una solicitud en
`McpApprovalBroker`; la llamada remota ocurre en `execute_approved()` despues de que el host apruebe
un grant ligado al nombre y a los argumentos exactos. El grant es de un solo uso. Los argumentos y
schemas se validan antes de la llamada, los campos reservados de aprobacion se rechazan y el texto y
contenido estructurado de la respuesta se redactan.

El plazo cubre escritura y espera de respuesta. Un timeout o JSON-RPC invalido termina el
proceso; el grant no se reutiliza ni se reintenta automaticamente. Si una llamada ya habia
comenzado, revisa su efecto externo antes de solicitar otra. El registro libera los procesos
al desconectar, al liberarse su propietario y al cerrar el interprete.

La fabrica del engine compone el registro productivo automaticamente; el arranque de procesos
sigue requiriendo `/mcp connect`. Los payloads pendientes se conservan solamente en memoria y el
broker persiste metadatos sin argumentos crudos en `mcp_client_approvals`. Tras reiniciar hay que
repetir la llamada para obtener una solicitud nueva; no se reejecuta una operacion anterior.

## Ciclo de vida para integradores

```python
from pathlib import Path

from nexo.mcp_client import McpClientManager
from nexo.mcp_external_registry import McpExternalToolRegistry

manager = McpClientManager.from_file(Path(".mcp.json"))
registry = McpExternalToolRegistry(agent_tool_registry, broker=approval_broker)
try:
    registry.connect_and_register(manager)
    # Usa registry como fachada del registro durante el alcance del turno.
finally:
    manager.close()
```

Los servidores se inician solo cuando `connect_and_register()` los solicita. Los errores por
servidor se guardan en `manager.errors`; un servidor deshabilitado no crea ningun proceso.
