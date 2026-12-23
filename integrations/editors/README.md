# Integraciones MCP con editores

🌐 **Español** · [English](README.en.md)

Nexo ofrece compatibilidad con editores y clientes de agentes mediante un servidor
MCP local por stdio. Por defecto arranca con las herramientas deshabilitadas; las
integraciones que necesiten las herramientas de Nexo
deben pasar `--enable` de forma explícita:

```powershell
python -m nexo.mcp_server --workspace . --enable
```

Requisito: el paquete `nexo-agent` instalado en el intérprete que lanza el editor
(por ejemplo, el `python` del `.venv` del checkout). Opciones del servidor:

| Opción | Efecto |
|---|---|
| `--enable` | Publica las herramientas MCP (opt-in explícito). |
| `--workspace <ruta>` | Abre la carpeta como proyecto (inventario, RAG e instrucciones). |
| `--working-directory <ruta>` | Añade la carpeta sin abrirla como proyecto. Excluyente con `--workspace`. |
| `--data-root <dir>` | Directorio nativo de datos de Nexo. |
| `--conversation-id <id>` | Conversación persistente de MCP (por defecto `mcp-default`). |

Esto no es un proveedor de modelos. OpenCode, Cursor, VS Code y Antigravity son
clientes MCP que pueden llamar a las herramientas gobernadas de Nexo. La
inferencia sigue pasando por los proveedores de modelo configurados: Ollama,
llama.cpp, servidores locales OpenAI-compatible, Anthropic nativo o proveedores
cloud OpenAI-compatible aprobados explícitamente.

Los clientes HTTP locales también pueden descubrir este contrato en
`GET /capabilities`, en los campos `mcp` y `editor_mcp`.

## OpenCode

OpenCode usa una entrada de servidor MCP local. Nexo publica el comando como array
para que rutas y argumentos no necesiten comillas de shell:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "nexo": {
      "type": "local",
      "command": ["python", "-m", "nexo.mcp_server", "--workspace", ".", "--enable"],
      "cwd": ".",
      "enabled": true,
      "timeout": 5000
    }
  },
  "tools": {
    "nexo_*": true
  }
}
```

## VS Code

Configuración del workspace (`.vscode/mcp.json`):

```json
{
  "servers": {
    "nexo": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "nexo.mcp_server", "--workspace", "${workspaceFolder}", "--enable"],
      "cwd": "${workspaceFolder}"
    }
  }
}
```

## Cursor

Configuración en `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "nexo": {
      "command": "python",
      "args": ["-m", "nexo.mcp_server", "--workspace", ".", "--enable"],
      "cwd": "."
    }
  }
}
```

## Antigravity

Antigravity se trata como un cliente compatible con MCP y usa la misma forma de
servidor stdio que Cursor, salvo que su configuración local exija otra ubicación
de archivo.

## Contrato de seguridad

- El servidor MCP usa stdio y no abre ningún puerto de red.
- Publicar herramientas requiere el opt-in explícito `--enable`.
- Las llamadas pasan por `AgentToolRegistry` y `risk_policy`.
- Las herramientas de escritura requieren aprobación explícita, y la aprobación
  nunca salta la política.
- Los resultados se redactan antes de devolverse por MCP.
