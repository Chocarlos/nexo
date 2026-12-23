# Contrato del action bridge

🌐 **Español** · [English](action-bridge.en.md)

`nexo/action_bridge.py` es el unico adaptador entre acciones del prepass por
turno y acciones persistentes del runtime.

## Direccion de conversion

- Prepass/turno: `nexo.contracts.AgentAction` usa `name`, `risk_level` y
  `requires_confirmation`.
- Runtime/job: `nexo.agent_actions.AgentAction` usa `action_type`,
  `risk_class`, `confirmation_policy` y `confirmation_token`.
- El puente convierte entre ambos formatos sin crear una tercera taxonomia.

## Reglas estables

- Las acciones se normalizan primero con `nexo/action_contracts.py`.
- Nombres legacy o de prepass son aliases; no son acciones nuevas.
- `risk_level` se degrada/sube a `risk_class` mediante politica explicita:
  lectura sigue siendo `READ_ONLY`, patches/escrituras pasan por clases de
  escritura, y riesgos altos requieren `confirm` o `confirm_strict`.
- `confirmation_token` solo existe en el lado runtime/job cuando la policy lo
  requiere; no debe exponerse como campo sugerido al modelo.
- La evidencia de origen usa `turn_prepass` o `runtime_job`; no mezclar ambos en
  el mismo artifact sin `persistent_job_bridge`.

## Prioridad de patches

Si el prepass y `ResponseCycle` producen patch en el mismo turno, el patch de
`ResponseCycle` gana. El artifact `persistent_job_bridge.patch_conflict=true`
deja trazabilidad de la colision. Si solo el prepass produjo patch, se adopta
como `pending_patch` para que el runtime aplique risk policy, approvals,
workspace locks y verifier antes de tocar disco.
