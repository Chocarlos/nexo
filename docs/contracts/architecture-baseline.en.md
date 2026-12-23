# Architecture baseline

🌐 [Español](architecture-baseline.md) · **English**

This document records known structural debt so it is not treated as desired
architecture.

## Known hotspots

- `nexo/http_handlers/payloads.py`: concentrates dashboard, workspace, models,
  tools and report endpoints. New endpoints must go to `http_routes_*` or a
  dedicated helper before growing this mixin.
- `nexo/commands/builtin.py`: keeps public commands and legacy compatibility. New
  commands must come in through plugins/loader or a domain mixin.
- `nexo/core.py`: the engine facade. New capabilities must live in existing
  services/mixins and be exposed with minimal delegation.
- `nexo/runtime/lifecycle.py` and `nexo/runtime/execution.py`: the center of the
  job/tick cycle. New changes should prefer auxiliary `runtime/*` modules when
  they do not modify central transitions.
- `nexo/response_cycle_flow.py`: keeps the main answer flow and historical
  orchestration debt. New responsibilities must move out to domain
  helpers/mixins before growing this file.
- `nexo/bridge/multiplexer.py` and `nexo/bridge/session.py`: management of the
  stdio bridge and per-conversation sessions; added to the hotspot baseline in
  October 2026.
- `nexo/model_caller.py`: model call orchestration and fallback; added to the
  hotspot baseline in October 2026.

## Import cycles

The baseline permits zero module-level cycles. Shared HTTP handler state types
live in `nexo.http_handlers.types`. Payloads import the concrete modules and
the package still exports both mixins.

There is no tolerated runtime cycle between `nexo.pipeline`, `nexo.pipeline_flow`
and `nexo.strategy`. Shared contracts must go through leaf modules:
`PipelineInterpretation`/`PipelineRun` live in `nexo.pipeline_types`, and
`StrategyDecision` lives in `nexo.contracts` with a compatible re-export from
`strategy.py`. `core_turns` computes a single `PipelineInterpretation` for the
turn and passes it to `response_cycle.run()`/`pipeline.run()`; direct callers
keep the interpretation fallback. The lazy import of `nexo.pipeline` inside
`pipeline_flow` exists only to keep `ThreadPoolExecutor` patchable in tests and
does not count as a module-level edge.

## Mechanical gate

`scripts/check_architecture.py` freezes this baseline as a ratchet:

- it fails if a new module-level cycle appears or a tolerated cycle grows;
- it fails if a documented hotspot exceeds its LOC ceiling;
- it reports when a baseline cycle or hotspot disappears so the recorded debt can
  be reduced.

The gate runs inside `python scripts/test_phases.py full`.

## General line limit

In addition to dedicated hotspot limits (`LOC_CEILINGS`), the gate sets a
general limit of 1,500 physical lines for every module under `nexo/`
(`GENERIC_LOC_CEILING` in `scripts/check_architecture.py`).

- Modules above the limit need to extract code into auxiliary modules unless
  an individual ceiling or exemption already covers the file.
- Existing exemptions (`LOC_EXEMPTIONS`) cap each file at its recorded size.
  Those caps may decrease as code is extracted.
- The gate reports exempted modules that fall below the general limit so the
  exemption can be removed.
- A ceiling or exemption pointing to a missing file fails the gate. Update the
  baseline when renaming one of those files.

`LOC_EXEMPTIONS` is empty. P7 retired the attachment, tool and graph exemptions
after extraction. Each facade has a ceiling below the general limit.
`model_caller.py` also has a ceiling below the general limit.

## Change rule

- Keep existing line ceilings and exemption caps unless an extraction documented
  here requires adjusting the baseline.
- Do not add new responsibilities to a hotspot without justifying why they do
  not fit in an auxiliary module.
- Do not introduce new cycles between `runtime`, `pipeline`, `patcher`,
  `commands`, `http_handlers` or `response_cycle`.
- If an exception is needed for compatibility, it must be documented here and
  covered by a test that pins the affected public contract.
