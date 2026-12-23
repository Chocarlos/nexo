# Action bridge contract

🌐 [Español](action-bridge.md) · **English**

`nexo/action_bridge.py` is the only adapter between per-turn prepass actions and
persistent runtime actions.

## Conversion direction

- Prepass/turn: `nexo.contracts.AgentAction` uses `name`, `risk_level` and
  `requires_confirmation`.
- Runtime/job: `nexo.agent_actions.AgentAction` uses `action_type`,
  `risk_class`, `confirmation_policy` and `confirmation_token`.
- The bridge converts between both formats without creating a third taxonomy.

## Stable rules

- Actions are first normalized with `nexo/action_contracts.py`.
- Legacy or prepass names are aliases; they are not new actions.
- `risk_level` is downgraded/upgraded to `risk_class` through an explicit policy:
  reads stay `READ_ONLY`, patches/writes go through write classes, and high risks
  require `confirm` or `confirm_strict`.
- `confirmation_token` only exists on the runtime/job side when the policy
  requires it; it must not be exposed to the model as a suggested field.
- Origin evidence uses `turn_prepass` or `runtime_job`; do not mix both in the
  same artifact without `persistent_job_bridge`.

## Patch priority

If the prepass and `ResponseCycle` produce a patch in the same turn, the
`ResponseCycle` patch wins. The `persistent_job_bridge.patch_conflict=true`
artifact keeps traceability of the collision. If only the prepass produced a
patch, it is adopted as `pending_patch` so the runtime applies the risk policy,
approvals, workspace locks and the verifier before touching disk.
