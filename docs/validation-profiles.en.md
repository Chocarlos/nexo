# Validation profiles

🌐 [Español](validation-profiles.md) · **English**

The answer cycle derives a ValidationProfile from the TurnIntent, the route and
the retrieved artifacts. ResponseValidator applies the requirements for patches,
review structure, evidence paths and coverage of the typed requirements. An
uncovered requirement is reported as `validation_blocked` in the turn result.
Direct validator calls without a profile keep their previous policy.

Jobs accept `artifacts.validation_profile` with `task_kind` (`answer`, `change`,
`fix`, `review`), `expected_actions` and `artifact_paths` (lists of strings).
ObjectiveEvaluator and JobObjectiveEvaluator require successful tool observations
for the requested requirements. Model text or generic tests do not replace a
security, accessibility, performance, documentation or platform audit. A malformed
profile blocks the closure. Without a profile the evaluator keeps its previous
behavior: the runtime does not derive a profile from `expected_actions`; only the
explicit profile applies.

Example: `{"task_kind":"change","expected_actions":["run_tests","audit_security"],
"artifact_paths":["main.rs"]}`. Requesting a requirement does not install a tool
to run it: if the matching tool does not exist, the job stays incomplete until
verifiable evidence is available.
