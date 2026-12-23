# Usar Nexo desde tu editor

🌐 **Español** · [English](editors.en.md)

Puedes usar las herramientas de Nexo desde OpenCode, Cursor, VS Code o Antigravity
mediante MCP. Tu editor sigue usando el modelo que tenga configurado; Nexo le
presta sus herramientas gobernadas (leer, buscar, editar con aprobación, ejecutar
tests…) con los mismos permisos que en el resto de superficies.

## Configurar en un minuto

1. Instala Nexo en el entorno de Python que lanzará tu editor
   ([Instalar Nexo](installation.md)).
2. Añade el servidor MCP en la configuración de tu editor. Por ejemplo, en VS Code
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

3. Reinicia el editor y comprueba que aparecen las herramientas del servidor
   `nexo` (por ejemplo `inspect_project`).

Las configuraciones para OpenCode, Cursor y Antigravity están en
[`integrations/editors/README.md`](../../integrations/editors/README.md).

## Qué conviene saber

- `--enable` es obligatorio para publicar herramientas: sin él, el servidor arranca
  sin ninguna, por seguridad.
- `--workspace <ruta>` abre la carpeta como proyecto; `--working-directory <ruta>`
  solo te da acceso sin indexarla.
- El servidor usa stdio: no abre ningún puerto.
- Las herramientas que escriben piden aprobación. Puedes decidir desde el editor,
  con `/mcp approvals` en una conversación de Nexo o en la Bandeja del Desktop.
- Los resultados se redactan antes de volver al editor.

## Extensión de VS Code

No hay todavía una extensión publicada. Si quieres construir una, el contrato
estable de la API local está en
[`integrations/vscode/README.md`](../../integrations/vscode/README.md).
