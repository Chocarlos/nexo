# Use Nexo from your editor

🌐 [Español](editors.md) · **English**

You can use Nexo's tools from OpenCode, Cursor, VS Code or Antigravity through
MCP. Your editor keeps using the model it has configured; Nexo lends it its
governed tools (read, search, edit with approval, run tests…) with the same
permissions as on every other surface.

## Set up in a minute

1. Install Nexo in the Python environment your editor will launch
   ([Install Nexo](installation.en.md)).
2. Add the MCP server to your editor's configuration. For example, in VS Code
   (`.vscode/mcp.json`):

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

3. Restart the editor and check that the tools of the `nexo` server show
   up (for example `inspect_project`).

The configurations for OpenCode, Cursor and Antigravity are in
[`integrations/editors/README.en.md`](../../integrations/editors/README.en.md).

## Good to know

- `--enable` is required to publish tools: without it, the server starts with
  none, for safety.
- `--workspace <path>` opens the folder as a project; `--working-directory <path>`
  only gives access without indexing it.
- The server uses stdio: it does not open any port.
- Tools that write ask for approval. You can decide from the editor, with
  `/mcp approvals` in a Nexo conversation or in the Desktop inbox.
- Results are redacted before going back to the editor.

## VS Code extension

There is no published extension yet. If you want to build one, the stable
contract of the local API is in
[`integrations/vscode/README.en.md`](../../integrations/vscode/README.en.md).
