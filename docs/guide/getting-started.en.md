# Getting started

🌐 [Español](getting-started.md) · **English**

This guide takes you from zero to your first task with Nexo in about ten minutes.
You need it installed ([Install Nexo](installation.en.md)).

## 1. Try the demo (no model, no network)

```powershell
nexo demo
```

The demo creates a sample project, attaches context, proposes a safe change,
simulates your approval and applies the patch. It ends with a report like this:

```text
# Nexo Demo
- Status: **ok**
- Decision: `approve`
## Flow
- mission_created:job_...
- context_attached:ctx_...
- diff_proposed:app.py
- approval_decision:approve
- patch_applied:app.py
```

Also try `nexo demo --decision reject`: the change is discarded. It needs no
Ollama, Docker or connection.

## 2. Open Nexo in your project

Go to your project's folder and start Nexo's terminal:

```powershell
cd C:\ruta\a\mi-proyecto
nexo run
```

With the `[tui]` extra installed and a real terminal you get the full-screen
terminal face; without them, `nexo run` explains what to install and you can use
`nexo exec` for one turn with no interface. If you prefer a desktop app, use the
[Desktop](desktop.en.md).

## 3. Ask in plain language

You do not need commands to work: describe the outcome you want and Nexo decides
whether to read files, search, run tests or prepare changes.

```text
Explícame la arquitectura de este proyecto.
Arregla este traceback y valida el resultado.
Crea un módulo de healthcheck con sus tests.
Revisa los riesgos de seguridad del instalador.
```

Nexo's runtime messages are in Spanish, so the examples above are too. You can
also write in English ("Explain the architecture of this project."): the model
understands it, although intent detection is tuned mainly for Spanish. Nexo
infers the work mode from your intent: "fix this error" triggers debugging,
"review the risks" a review, "explain" an explanation.

## 4. Approve or reject changes

By default, every conversation starts in **Ask first** mode (`ask`): Nexo reads
and searches freely, but asks for your approval before editing files, running
commands or sending anything to the cloud.

- `/approve` approves the pending action.
- `/deny` rejects it.
- `/cancel` discards the current mission or action.

Sensitive actions (for example `git push` or deleting files) also require you to
type an exact confirmation text. More details in
[Permissions and safety](permissions-and-safety.en.md).

## 5. Commands worth knowing

| Command | What for |
|---|---|
| `/status` | What Nexo is doing now and what it needs from you |
| `/help` | List of available commands |
| `/effort high` | More analysis depth on the next turn |
| `/model` | See or change the model |
| `/permissions` | See or change the conversation's permission mode |
| `/web` | See or change the conversation's network permission (off by default) |
| `/doctor` | System diagnostics |

The full list is in the [command reference](commands.en.md).

## 6. Give Nexo instructions about your project

```powershell
nexo init
```

Creates a `NEXO.md` at the project root (without overwriting an existing one).
Write your rules there: conventions, how to run the tests, what not to touch.
Nexo reads it every session. If there is no `NEXO.md`, it uses `AGENTS.md`,
`CLAUDE.md`, `CODEX.md` or `README.md`, in that order.

You can place another instruction file in a subtree. For a task that
mentions `@file:src/billing/calculate.py`, Nexo reads applicable layers from
the root through `src/billing`. Each layer shows its path, scope, priority,
fingerprint, and modification time. Explicit mentions determine the scope
when sibling directories contain files with the same name. Layers complement
the general rules within their directory and operate under runtime permissions.

## 7. Long missions

For multi-step objectives, create a mission:

```text
/mission new Sube la cobertura del módulo de pagos al 90 %
/status
/mission diff <id>
/mission report <id>
```

The mission plans, runs steps, asks for approval when needed and leaves a report
with the evidence. You can also follow it from the [web Console](console.en.md) or
the Desktop.

## Something not working?

Start with `nexo doctor` and the [Troubleshooting](troubleshooting.en.md) guide.
