# Skills ejecutables

🌐 **Español** · [English](skill-runtime.en.md)

Una Skill habilitada puede activarse manualmente para la conversacion:

```text
/skills list
/skills enable mi-skill
/skill mi-skill
/skill
/skill off
```

Las Skills builtin estan habilitadas por defecto; las instaladas requieren habilitacion explicita.
`/skill <id>` verifica el paquete y prepara sus tools contra el registro real. La seleccion manual
se conserva hasta `off` o el cierre de la sesion. Las restricciones de modo del manifest siguen
vigentes: por ejemplo, `implementation` requiere Construir o Depurar. El comando informa si la
preparacion esta bloqueada en el modo actual.

## Auditoria y cumplimiento

`NEXO_SKILL_TOOL_ENFORCEMENT` controla las restricciones declaradas:

| Valor | Comportamiento |
| --- | --- |
| `audit` (predeterminado) | Registra divergencias y conserva la ejecucion existente. |
| `enforce` | Bloquea tools fuera de la declaracion, paquetes modificados/revocados y preparaciones invalidas. |
| `off` | Desactiva esta auditoria de Skills. |

Los tres valores conservan permisos, fences de workspace, aprobaciones, restricciones del modo
de mision y redaccion. Una Skill nunca concede autoridad adicional. En `enforce`, las tools
anunciadas tambien se filtran por la Skill activa. Una llamada rechazada no solicita aprobacion
ni alcanza el handler. En `audit`, una violacion genera `skill_tool_violation`; las ejecuciones
declaradas generan `skill_tool_execution`, con ids y nombre de tool sin argumentos crudos.

Los nombres declarativos `run_relevant_tests` y `run_full_test_suite` se resuelven a `run_tests`;
`read_dependencies` se resuelve a `expand_dependencies`. Los manifests deben declarar `tool_scopes`
correctos: lectura, escritura o red. Las tools de tests y propuestas builtin declaran su scope
real, pero siguen pasando por las aprobaciones y restricciones del registro.

## Turnos, jobs y aprobaciones

El turno captura una seleccion inmutable y la libera al terminar, incluso tras una excepcion.
Las tools declaradas por Skills seleccionadas al mismo nivel forman una union; un scope anidado
se intersecta con sus padres y no puede ampliar sus permisos.

Los jobs guardan ids, digests, tools permitidas y resultado de preparacion, sin copiar las
instrucciones completas. Las invocaciones del runtime restauran ese scope y revalidan la Skill.
En `enforce`, un paquete deshabilitado, ausente o con otro digest bloquea la accion, tambien
despues de recargar el job. Restaurar el paquete verificado o crear un job nuevo permite adoptar
otra version; un cambio de paquete no modifica silenciosamente un job anterior.

Una solicitud MCP captura tambien el scope de Skill que la origino. Aprobarla mas tarde no
amplia ese scope ni elimina las restricciones actuales. Cambiar de Skill, deshabilitarla o
activar `enforce` no convierte un grant pendiente en permiso para una operacion que estaba
fuera de su declaracion.