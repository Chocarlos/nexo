# Documentación de Nexo

🌐 **Español** · [English](README.en.md)

La documentación tiene dos niveles: **guías** para usar Nexo, cortas y paso a
paso, y **referencia técnica** completa para quien quiera conocerlo a fondo o
contribuir.

## Guías de usuario

| Guía | Para qué |
|---|---|
| [Instalar Nexo](guide/installation.md) | Requisitos, instalación, extras y desinstalación |
| [Primeros pasos](guide/getting-started.md) | De cero a tu primera tarea en diez minutos |
| [Nexo Desktop](guide/desktop.md) | La app de escritorio: conversaciones, misiones y aprobaciones |
| [Terminal](guide/terminal.md) | La cara de terminal |
| [Console web y API local](guide/console.md) | Operar Nexo desde el navegador o desde scripts |
| [Permisos y seguridad](guide/permissions-and-safety.md) | Qué hace solo, qué te pregunta y cómo deshacer |
| [Modelos](guide/models.md) | Ollama, llama.cpp, OpenAI-compatible, Anthropic y la nube |
| [Referencia de comandos](guide/commands.md) | Comandos `nexo …` y `/…` |
| [Skills y extras](guide/skills-and-extras.md) | Ampliar Nexo sin comprometer tu equipo |
| [Editores (MCP)](guide/editors.md) | Usar Nexo desde VS Code, Cursor u OpenCode |
| [Licencia de uso](guide/licensing.md) | Edición Free e importación de licencias |
| [Datos y privacidad](guide/data-and-privacy.md) | Qué se guarda, dónde y qué sale de tu equipo |
| [Solución de problemas](guide/troubleshooting.md) | Errores frecuentes y cómo resolverlos |

## Referencia técnica

**Producto**

- [Estado del proyecto](project-status.md): qué está listo, qué falta y la última
  verificación.
- [Arquitectura](architecture.md): superficies, ciclo del turno, misiones,
  recuperación de contexto, persistencia y mapa del código.
- [Configuración](configuration.md): todas las variables de entorno y archivos.
- [Modelo de seguridad](security-model.md): clases de riesgo, ejecución de tests y
  sus límites.

**Modelos y agentes**

- [Configuración de modelos](model-configuration.md) y
  [proveedor Anthropic](anthropic-provider.md)
- [Perfiles de validación](validation-profiles.md)
- [Política cloud por proyecto](project-cloud-policy.md)
- [Benchmark GraphRAG](graphrag-benchmark.md)

**Extensiones**

- [Skills](skills.md), [extras](extras.md) y [plugins](plugins.md)
- [MCP y HTTP en procesos separados](mcp-http-contract.md)

**Distribución**

- [Distribución del Desktop](desktop-release.md), [releases y updater](releases.md)
  y [contrato de actualización](update-contract.md)
- [Diagnósticos locales](diagnostics-telemetry.md)
- [Desarrollo y empaquetado del Desktop](../desktop/README.md) y su
  [revisión de seguridad](../desktop/docs/desktop-security.md)

**Calidad**

- [Testing y CI](testing.md), [product-check](beta-readiness.md) y
  [portabilidad Linux](linux-portability.md)

## Contratos

Los contratos fijan formatos e invariantes que el código y los tests respetan.

| Contrato | Superficie |
|---|---|
| [local-http.md](contracts/local-http.md) | API HTTP local (`nexo.local_http`) |
| [desktop-bridge.md](contracts/desktop-bridge.md) | Protocolo NDJSON del Desktop |
| [conversation-filesystem.md](contracts/conversation-filesystem.md) | Conversaciones, carpetas y matriz de permisos |
| [conversation-catalog.md](contracts/conversation-catalog.md) | Catálogo de conversaciones |
| [conversation-attachments.md](contracts/conversation-attachments.md) | Adjuntos |
| [integrations.md](contracts/integrations.md) | VS Code, MCP, aprobaciones, web y GitHub |
| [action-bridge.md](contracts/action-bridge.md) | Acciones del turno y del runtime |
| [license-artifact.md](contracts/license-artifact.md) | Licencias firmadas |
| [architecture-baseline.md](contracts/architecture-baseline.md) | Deuda estructural y gate de arquitectura |

Integraciones con editores: [`integrations/editors`](../integrations/editors/README.md)
y [`integrations/vscode`](../integrations/vscode/README.md).

## Idiomas

Cada documento tiene su versión en inglés junto a él (`X.en.md`). El español es la
versión de referencia; si encuentras una diferencia, manda el español.
