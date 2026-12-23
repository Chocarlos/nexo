# Local technical diagnostics

🌐 [Español](diagnostics-telemetry.md) · **English**

Nexo sends no telemetry by default. The `NEXO_DIAGNOSTICS_ENABLED=1` variable
enables an opt-in local export to `.nexo_data/diagnostics/events.jsonl`.

The contract only accepts bounded technical events and allowlisted fields:
availability status, counters, platform and major version. Prompts, answers, file
contents, paths, repository names, patches, secrets, tokens and raw logs are never
stored. The module contains no network client; if a remote transport is ever
added, there must be a separate contract, explicit consent and a no-egress test
with the variable disabled.

The file is written atomically. If the process cannot create the local folder,
diagnostics stay useful and the event is dropped without interrupting the runtime.
