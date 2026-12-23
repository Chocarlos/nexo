# Baseline de arquitectura

🌐 **Español** · [English](architecture-baseline.en.md)

Este documento registra deuda estructural conocida para que no se trate como
arquitectura deseada.

## Hotspots conocidos

- `nexo/http_handlers/payloads.py`: concentra endpoints de dashboard,
  workspace, models, tools y reportes. Nuevos endpoints deben ir a
  `http_routes_*` o un helper dedicado antes de ampliar este mixin.
- `nexo/commands/builtin.py`: conserva comandos publicos y compat legacy.
  Nuevos comandos deben entrar por plugins/loader o un mixin de dominio.
- `nexo/core.py`: fachada del engine. Nuevas capacidades deben vivir en
  servicios/mixins existentes y exponerse con delegacion minima.
- `nexo/runtime/lifecycle.py` y `nexo/runtime/execution.py`: son el
  centro del ciclo job/tick. Cambios nuevos deben preferir `runtime/*`
  auxiliares cuando no modifiquen transiciones centrales.
- `nexo/response_cycle_flow.py`: conserva el flujo principal de respuesta y
  deuda historica de orquestacion. Nuevas responsabilidades deben salir a
  helpers/mixins de dominio antes de ampliar este archivo.
- `nexo/bridge/multiplexer.py` y `nexo/bridge/session.py`: gestion del bridge
  stdio y sesiones por conversacion; incorporados a la baseline de hotspots en octubre de 2026.
- `nexo/model_caller.py`: orquestacion de llamadas a modelos y fallback;
  incorporado a la baseline de hotspots en octubre de 2026.

## Ciclos de importación

La baseline no admite ciclos module-level. Los tipos de estado compartidos del
handler HTTP viven en `nexo.http_handlers.types`. Los payloads importan sus
módulos concretos y la fachada conserva las exportaciones de ambos mixins.

No hay ciclo runtime tolerado entre `nexo.pipeline`, `nexo.pipeline_flow`
y `nexo.strategy`. Los contratos compartidos deben pasar por modulos hoja:
`PipelineInterpretation`/`PipelineRun` viven en `nexo.pipeline_types`, y
`StrategyDecision` vive en `nexo.contracts` con reexport compatible desde
`strategy.py`. `core_turns` calcula una sola `PipelineInterpretation` para el
turno y la pasa a `response_cycle.run()`/`pipeline.run()`; los callers directos
conservan fallback de interpretacion. El import perezoso de `nexo.pipeline`
dentro de `pipeline_flow` existe solo para conservar la patchabilidad de
`ThreadPoolExecutor` en tests y no cuenta como arista module-level.

## Gate mecanico

`scripts/check_architecture.py` congela esta baseline como ratchet:

- falla si aparece un ciclo module-level nuevo o si un ciclo tolerado crece;
- falla si un hotspot documentado supera su techo de LOC;
- falla si un modulo no listado supera el techo generico de LOC o si una
  exencion supera su cap (ver siguiente seccion);
- informa cuando un ciclo o hotspot de la baseline desaparece para poder
  reducir la deuda registrada.

El gate se ejecuta dentro de `python scripts/test_phases.py full`.

## Techo generico de LOC

Ademas de los techos especificos de hotspots (`LOC_CEILINGS`), el gate impone
un techo generico de 1500 lineas fisicas a CUALQUIER modulo de `nexo/`
(`GENERIC_LOC_CEILING` en `scripts/check_architecture.py`):

- un modulo que no este en `LOC_CEILINGS` ni en `LOC_EXEMPTIONS` y supere el
  umbral rompe el gate hasta que se extraiga codigo a un modulo auxiliar;
- las exenciones existentes (`LOC_EXEMPTIONS`) congelan la deuda con el LOC
  real al congelarlas como cap individual: pueden reducirse, NO crecer;
- una exencion cuyo archivo baje del umbral generico se reporta como
  `[info]` para retirar la entrada y reducir la deuda registrada;
- una exencion que apunte a una ruta inexistente es un error (igual que un
  hotspot inexistente): un renombre no desactiva el ratchet en silencio.

`LOC_EXEMPTIONS` está vacío. P7 retiró las exenciones de adjuntos, herramientas
y grafo tras su extracción. Cada fachada conserva un techo inferior al general.
`model_caller.py` también tiene un techo inferior al general.

## Regla de cambio

- No subir techos de LOC (`LOC_CEILINGS`), el techo generico
  (`GENERIC_LOC_CEILING`) ni los caps de `LOC_EXEMPTIONS` sin una extraccion
  a modulo auxiliar documentada aqui; subir techos es exactamente el drift
  que este gate frena.
- No agregar responsabilidades nuevas a un hotspot sin justificar por que no
  cabe en un modulo auxiliar.
- No introducir ciclos nuevos entre `runtime`, `pipeline`, `patcher`,
  `commands`, `http_handlers` o `response_cycle`.
- Si una excepcion es necesaria por compatibilidad, debe documentarse aqui y
  cubrirse con un test que fije el contrato publico afectado.
