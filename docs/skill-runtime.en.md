# Executable Skills

🌐 [Español](skill-runtime.md) · **English**

An enabled Skill can be activated manually for the conversation:

```text
/skills list
/skills enable my-skill
/skill my-skill
/skill
/skill off
```

Builtin Skills are enabled by default; installed Skills require explicit enablement.
`/skill <id>` verifies the package and prepares its tools against the real registry. Manual
selection lasts until `off` or session closure. Manifest mode restrictions still apply: for
example, `implementation` requires Build or Debug. The command reports a preparation blocked
by the current mode.

## Audit and enforcement

`NEXO_SKILL_TOOL_ENFORCEMENT` controls declared restrictions:

| Value | Behavior |
| --- | --- |
| `audit` (default) | Records mismatches while preserving existing execution. |
| `enforce` | Blocks undeclared tools, changed/revoked packages, and invalid preparations. |
| `off` | Disables this Skill audit. |

All values preserve permissions, workspace fences, approvals, mission mode restrictions, and
redaction. A Skill never grants additional authority. In `enforce`, advertised tools are also
filtered by the active Skill. A rejected call neither requests approval nor reaches the handler.
In `audit`, a violation emits `skill_tool_violation`; declared executions emit
`skill_tool_execution`, with Skill ids and tool names but no raw arguments.

Declarative names `run_relevant_tests` and `run_full_test_suite` resolve to `run_tests`;
`read_dependencies` resolves to `expand_dependencies`. Manifests must declare correct
`tool_scopes`: read, write, or network. Builtin test and proposal tools declare their actual
scope while retaining all registry approvals and restrictions.

## Turns, jobs, and approvals

A turn captures an immutable selection and releases it on completion, including exceptions.
Tools declared by Skills selected at the same level form a union; a nested scope intersects
with its parents and cannot broaden them.

Jobs retain ids, digests, allowed tools, and preparation results without copying full
instructions. Runtime invocations restore this scope and revalidate the Skill. In `enforce`,
a disabled, missing, or changed package blocks the action, including after reloading the job.
Restore the verified package or create a new job to adopt another version; package changes do
not silently change an existing job.

An MCP request also captures its originating Skill scope. Later approval cannot broaden this
scope or remove current restrictions. Switching Skills, disabling one, or enabling `enforce`
does not turn a pending grant into permission for an operation outside its declaration.