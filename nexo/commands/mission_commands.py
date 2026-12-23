from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.agent_profiles import default_agent_profile_registry
from nexo.commands.base import CommandContext, CommandResult
from nexo.subagent_acceptance import parse_requirements, redact_surface_value

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime


_SUBAGENT_USAGE = "/mission subagents <id> [--roles reviewer,architect] [--requirements JSON]"
_SUBAGENT_RECEIPTS_USAGE = "/mission subagent-receipts <id> [delegation_id]"
_SUBAGENT_REVIEW_USAGE = "/mission subagent-review <id> <delegation_id> <task_id> <decisiones_JSON>"
_SUBAGENT_APPLY_USAGE = "/mission subagent-apply <id> <delegation_id> <task_id> [digest] [token]"


def _subagent_role_names() -> tuple[str, ...]:
    return tuple(profile.name for profile in default_agent_profile_registry().list_profiles())


def mission_help() -> str:
    return (
        "Console (CLI) - lanzar y revisar misiones:\n"
        "- /mission new <objetivo> [--model <alias>] [--effort <nivel>] [--worktree <name>] [@file:..]\n"
        "- /mission fork <id> --worktree <name> [objetivo opcional]\n"
        "- /mission cleanup <id>  preparar cleanup gobernado del worktree asociado\n"
        "- /mission diff <id>     ver el diff propuesto (redactado)\n"
        "- /mission report <id>   ubicar el reporte\n"
        f"- {_SUBAGENT_USAGE}  delegar en subagentes aislados (por defecto: reviewer)\n"
        f"  Roles validos: {', '.join(_subagent_role_names())}.\n"
        f"- {_SUBAGENT_RECEIPTS_USAGE}  consultar entregas y veredictos del padre\n"
        f"- {_SUBAGENT_REVIEW_USAGE}  registrar revision por requisito\n"
        f"- {_SUBAGENT_APPLY_USAGE}  integrar una entrega acreditada y aprobada\n"
        "- /mission pr <id>       generar draft de PR local (sin egress)\n"
        "- /mission models        model_aliases / efforts validos\n"
        "Estado y approvals: /status y /approve <id>."
    )


def render_mission_diff(view: dict) -> str:
    files = view.get("files", []) if isinstance(view, dict) else []
    if not files:
        return "Sin diff propuesto para esta mision."
    summary = view.get("summary", {}) if isinstance(view, dict) else {}
    lines = [
        f"Diff propuesto ({summary.get('files', len(files))} archivo(s), "
        f"+{summary.get('additions', 0)}/-{summary.get('deletions', 0)}):"
    ]
    for entry in files[:20]:
        flag = " [sensible]" if entry.get("sensitive") else ""
        lines.append(
            f"- {entry.get('path', '?')} +{entry.get('additions', 0)}/-{entry.get('deletions', 0)} "
            f"[{entry.get('risk_class', '?')}]{flag}"
        )
    if view.get("safe_diff_patch"):
        lines.append("(safe_diff.patch disponible y redactado)")
    return "\n".join(lines)


def _run_mission_subagents(runtime: AgentRuntime, rest: str) -> CommandResult:
    usage = f"Uso: {_SUBAGENT_USAGE}. Despachados: 0."
    requirements = None
    decompose_with_model = False
    prefix = rest
    if re.search(r"(?:^|\s)--requirements(?:\s+|$)", rest):
        before, raw_tail = re.split(r"(?:^|\s)--requirements(?:\s+|$)", rest, maxsplit=1)
        tail = raw_tail.lstrip()
        if not tail:
            return CommandResult(handled=True, user_message="Requisitos invalidos: falta JSON. Despachados: 0.")
        try:
            decoded, end_idx = json.JSONDecoder().raw_decode(tail)
            requirements = parse_requirements(decoded)
        except ValueError as exc:
            return CommandResult(handled=True, user_message=f"Requisitos invalidos: {exc} Despachados: 0.")
        prefix = f"{before} {tail[end_idx:]}".strip()

    if re.search(r"(?:^|\s)--decompose(?:\s+|$)", prefix):
        decompose_with_model = True
        prefix = re.sub(r"(?:^|\s)--decompose(?:\s+|$)", " ", prefix).strip()

    verify_staged_patches = False
    if re.search(r"(?:^|\s)--verify(?:\s+|$)", prefix):
        verify_staged_patches = True
        prefix = re.sub(r"(?:^|\s)--verify(?:\s+|$)", " ", prefix).strip()

    tokens = prefix.split(maxsplit=2)
    if not tokens or tokens[0].startswith("--"):
        return CommandResult(handled=True, user_message=usage)

    roles = ("reviewer",)
    if len(tokens) > 1:
        if len(tokens) != 3 or tokens[1] != "--roles":
            return CommandResult(handled=True, user_message=usage)
        roles = tuple(part.strip() for part in tokens[2].split(","))
        if not all(roles):
            return CommandResult(handled=True, user_message=usage)

    canonical_roles = _subagent_role_names()
    invalid_roles = f"Roles desconocidos. Roles validos: {', '.join(canonical_roles)}. Despachados: 0."
    if any(role not in canonical_roles for role in roles):
        return CommandResult(handled=True, user_message=invalid_roles)

    job_id = tokens[0]
    kwargs: dict[str, object] = {"roles": roles}
    if requirements is not None:
        kwargs["requirements"] = requirements
    if decompose_with_model:
        kwargs["decompose_with_model"] = True
    if verify_staged_patches:
        kwargs["verify_staged_patches"] = True
    outcome = runtime.run_subagents_for_job(job_id, **kwargs)  # type: ignore[arg-type]
    if outcome is None:
        return CommandResult(
            handled=True,
            user_message="Subagentes no disponibles: falta model_caller o el job no existe. Despachados: 0.",
        )
    if outcome.get("status") == "rejected" and outcome.get("reason") == "unknown_roles":
        return CommandResult(handled=True, user_message=invalid_roles)
    if outcome.get("reason") == "budget_ledger_unavailable":
        return CommandResult(handled=True, user_message="Contabilidad durable no disponible. Despachados: 0.")
    if outcome.get("reason") == "llm_token_budget_exceeded":
        return CommandResult(handled=True, user_message="Presupuesto de tokens del job agotado. Despachados: 0.")

    status = outcome.get("status", "resultados disponibles")
    dispatched = outcome.get("dispatched", 0)
    if status == "cancelled":
        return CommandResult(
            handled=True,
            user_message=f"Delegacion de subagentes cancelada para {job_id}. "
            f"Resultados publicados: 0. Despachados: {dispatched}.",
        )
    if status == "awaiting_approval":
        return CommandResult(
            handled=True,
            user_message=f"Delegacion remota pendiente de aprobacion para {job_id}. Usa /approve o /cancel. "
            f"Despachados: {dispatched}.",
        )

    results = outcome.get("results", []) or []
    lines = [
        f"Subagentes para {outcome.get('job_id', job_id)}: {len(results)} resultado(s). "
        f"Estado: {status}. Despachados: {dispatched}."
    ]
    delegation_id = outcome.get("delegation_id")
    if delegation_id:
        lines.append(f"Recibo: /mission subagent-receipts {job_id} {delegation_id}")
    tokens = outcome.get("job_tokens_used")
    if isinstance(tokens, int):
        lines.append(f"Consumo total del job: {tokens} tokens registrados.")
    receipts = [item for item in results if isinstance(item, dict)]
    for item in receipts[:10]:
        item_status = item.get("status", "?")
        detail = ""
        if item_status == "failed" and item.get("error_code") == "invalid_json_output":
            detail = " motivo=invalid_json_output (salida JSON invalida tras el reintento)"
        delivery = item.get("delivery_state")
        if delivery:
            detail += f" entrega={delivery}"
        verdict = item.get("parent_verdict")
        if verdict:
            detail += f" veredicto={verdict}"
        receipt_id = item.get("receipt_id")
        if receipt_id:
            detail += f" recibo={receipt_id}"
        covered = item.get("covered_requirement_ids")
        missing = item.get("missing_requirement_ids")
        if isinstance(covered, list) and isinstance(missing, list):
            detail += f" requisitos={len(covered)}/{len(covered) + len(missing)}"
        task_tag = f"task={item['task_id']} " if item.get("task_id") else ""
        lines.append(f"- {task_tag}rol={item.get('role', '?')} status={item_status}{detail}")
    if any(item.get("findings") for item in receipts):
        lines.append("Los hallazgos se guardaron en el job.")
    if any(item.get("proposed_patch") for item in receipts):
        lines.append("Los patches propuestos requieren el approval del padre.")
    lines.append(f"Sigue: /mission report {job_id}")
    return CommandResult(
        handled=True,
        user_message="\n".join(lines),
        memory_note=f"Console: subagents {','.join(roles)} ejecutados para {job_id}.",
    )


def _shrink_json_leaves(value: object, *, max_str: int) -> object:
    if isinstance(value, str):
        return value if len(value) <= max_str else f"{value[:max_str]}..."
    if isinstance(value, list):
        return [_shrink_json_leaves(item, max_str=max_str) for item in value]
    if isinstance(value, tuple):
        return [_shrink_json_leaves(item, max_str=max_str) for item in value]
    if isinstance(value, dict):
        return {str(k): _shrink_json_leaves(v, max_str=max_str) for k, v in value.items()}
    return value


def _render_redacted_json(payload: object, *, max_chars: int = 16000) -> str:
    redacted = redact_surface_value(payload)
    rendered = json.dumps(redacted, ensure_ascii=False, indent=2)
    if len(rendered) <= max_chars:
        return rendered
    for cap in (600, 240, 120):
        rendered = json.dumps(_shrink_json_leaves(redacted, max_str=cap), ensure_ascii=False, indent=2)
        if len(rendered) <= max_chars:
            return rendered
    return rendered


def _read_subagent_receipts(runtime: AgentRuntime, rest: str) -> CommandResult:
    args = rest.split()
    if not 1 <= len(args) <= 2:
        return CommandResult(handled=True, user_message=f"Uso: {_SUBAGENT_RECEIPTS_USAGE}")
    records = runtime.subagent_receipts(args[0], args[1] if len(args) == 2 else None)
    if not records:
        return CommandResult(handled=True, user_message="Sin recibos acreditados de delegacion para este trabajo.")
    return CommandResult(
        handled=True,
        user_message=_render_redacted_json(records),
    )


def _review_subagent(runtime: AgentRuntime, rest: str) -> CommandResult:
    verify_first = False
    cleaned_rest = rest
    if re.search(r"(?:^|\s)--verify(?:\s+|$)", cleaned_rest):
        verify_first = True
        cleaned_rest = re.sub(r"(?:^|\s)--verify(?:\s+|$)", " ", cleaned_rest).strip()
    args = cleaned_rest.split(maxsplit=3)
    if len(args) != 4:
        return CommandResult(handled=True, user_message=f"Uso: {_SUBAGENT_REVIEW_USAGE}")
    job_id, delegation_id, task_id, decisions_json = args
    if verify_first:
        runtime.verify_subagent_patch_tests(job_id, delegation_id, task_id, actor="parent")
    receipt = runtime.review_subagent_delivery(
        job_id, delegation_id, task_id, json.loads(decisions_json), actor="parent"
    )
    return CommandResult(
        handled=True,
        user_message=_render_redacted_json(receipt),
    )


def handle_mission_command(user_input: str, context: CommandContext) -> CommandResult:
    """Console CLI (GAP-NEXO-003/014): lanzar/revisar misiones in-process."""
    from nexo import console_cli
    from nexo.context_mentions import strip_mentions
    from nexo.contracts import ReasoningEffort
    from nexo.job_model_routing import KNOWN_MODEL_ALIASES

    runtime = getattr(context, "agent_runtime", None)
    registry = getattr(context, "tool_registry", None)
    parts = user_input.split(maxsplit=2)
    sub = parts[1].lower() if len(parts) > 1 else ""
    rest = parts[2] if len(parts) > 2 else ""

    if sub in {"", "help", "ayuda"}:
        return CommandResult(handled=True, user_message=mission_help())
    if sub == "models":
        aliases = ", ".join(sorted(KNOWN_MODEL_ALIASES))
        efforts = ", ".join(effort.value for effort in ReasoningEffort)
        return CommandResult(handled=True, user_message=f"model_aliases: {aliases}\nefforts: {efforts}")
    if runtime is None:
        return CommandResult(
            handled=True,
            user_message="La Console necesita un runtime activo (no disponible en esta sesion).",
        )

    try:
        if sub in {"new", "nueva", "run", "lanzar"}:
            args = console_cli.parse_mission_args(rest)
            if not args["text"]:
                return CommandResult(
                    handled=True,
                    user_message="Uso: /mission new <objetivo> [--model X] [--effort Y] [--worktree NAME] [@file:..]",
                )
            objective = strip_mentions(args["text"]) or args["text"]
            job = console_cli.console_new_mission(
                runtime,
                registry,
                objective=objective,
                mentions=args["text"],
                model_alias=args["model_alias"],
                reasoning_effort=args["reasoning_effort"],
                worktree_name=args["worktree_name"],
                autonomous=args["autonomous"],
            )
            artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
            ctx_ids = artifacts.get("context_item_ids", []) or []
            tokens = artifacts.get("context_token_estimate", 0) or 0
            raw_worktree = artifacts.get("worktree")
            worktree = raw_worktree if isinstance(raw_worktree, dict) else {}
            lines = [
                f"Mision creada: {job.job_id} ({job.status})",
                f"- objetivo: {objective}",
                f"- modelo: {args['model_alias'] or 'default'} | effort: {args['reasoning_effort'] or 'default'}",
                f"- worktree: {worktree.get('name')}" if worktree else "- worktree: checkout principal",
                f"- contexto: {len(ctx_ids)} item(s), ~{tokens} tokens" if ctx_ids else "- contexto: ninguno",
                f"Sigue: /status | /approve {job.job_id} | /mission diff {job.job_id} | /mission report {job.job_id}",
            ]
            return CommandResult(
                handled=True,
                user_message="\n".join(lines),
                memory_note=f"Console: mision {job.job_id} creada via CLI.",
            )
        if sub == "fork":
            args = console_cli.parse_mission_fork_args(rest)
            if not args["source_job_id"] or not args["worktree_name"]:
                return CommandResult(
                    handled=True,
                    user_message="Uso: /mission fork <id> --worktree NAME [objetivo opcional]",
                )
            job = console_cli.console_fork_mission(
                runtime,
                registry,
                source_job_id=args["source_job_id"],
                worktree_name=args["worktree_name"],
                objective=args["objective"],
            )
            artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
            raw_worktree = artifacts.get("worktree")
            worktree = raw_worktree if isinstance(raw_worktree, dict) else {}
            lines = [
                f"Fork de mision creado: {job.job_id} ({job.status})",
                f"- origen: {args['source_job_id']}",
                f"- objetivo: {job.objective}",
                f"- worktree: {worktree.get('name', '')}",
                f"Sigue: /status | /mission report {job.job_id}",
            ]
            return CommandResult(
                handled=True,
                user_message="\n".join(lines),
                memory_note=f"Console: fork {job.job_id} creado desde {args['source_job_id']}.",
            )
        if sub in {"cleanup", "clean"}:
            job_id = rest.strip().split()[0] if rest.strip() else ""
            if not job_id:
                return CommandResult(handled=True, user_message="Uso: /mission cleanup <id>")
            from nexo.shell_runner import PendingAction

            plan = console_cli.console_cleanup_worktree_plan(runtime, registry, job_id)
            project_context = getattr(context, "project_context", None) or getattr(registry, "project_context", None)
            root = getattr(getattr(project_context, "profile", None), "root_path", None) or Path.cwd()
            pending = PendingAction(
                description=f"Eliminar worktree Git gestionado de la mision {job_id}",
                argv=list(plan.argv),
                cwd=str(Path(root)),
                requires_confirmation=True,
                origin="user",
                risk_class="SHELL_GIT_WRITE",
                confirmation_policy="confirm_strict",
                confirmation_token="git worktree",
            )
            return CommandResult(
                handled=True,
                user_message=(
                    "Cleanup de worktree de mision preparado, pendiente de confirmacion estricta.\n"
                    f"- mision: {job_id}\n"
                    f"- worktree: {plan.name}\n"
                    f"- path: {plan.path}\n"
                    "No usa --force; si el worktree esta sucio, Git lo rechazara.\n"
                    "Escribe exactamente: git worktree"
                ),
                memory_note=f"Console: cleanup de worktree preparado para {job_id}.",
                pending_action=pending,
            )
        if sub == "diff":
            job_id = rest.strip().split()[0] if rest.strip() else ""
            if not job_id:
                return CommandResult(handled=True, user_message="Uso: /mission diff <id>")
            view = console_cli.console_diff(runtime, registry, job_id)
            return CommandResult(handled=True, user_message=render_mission_diff(view))
        if sub == "report":
            job_id = rest.strip().split()[0] if rest.strip() else ""
            if not job_id:
                return CommandResult(handled=True, user_message="Uso: /mission report <id>")
            path = console_cli.console_report_path(runtime, job_id)
            message = f"Reporte: {path}" if path else "El reporte aun no se ha generado para esta mision."
            return CommandResult(handled=True, user_message=message)
        if sub == "subagents":
            return _run_mission_subagents(runtime, rest)
        if sub == "subagent-receipts":
            return _read_subagent_receipts(runtime, rest)
        if sub == "subagent-review":
            return _review_subagent(runtime, rest)
        if sub == "subagent-apply":
            args = rest.split(maxsplit=4)
            if not 3 <= len(args) <= 5:
                return CommandResult(handled=True, user_message=f"Uso: {_SUBAGENT_APPLY_USAGE}")
            job_id, delegation_id, task_id = args[:3]
            result = runtime.apply_subagent_proposal(
                job_id,
                delegation_id,
                task_id,
                approved_digest=args[3] if len(args) >= 4 else "",
                confirmation_token=args[4] if len(args) == 5 else "",
            )
            return CommandResult(handled=True, user_message=_render_redacted_json(result))
        if sub == "pr":
            # NX-08 / GAP-NEXO-012: draft de PR LOCAL desde la mision (sin egress).
            # El envio real sigue detras del conector GitHub gated (opt-in).
            job_id = rest.strip().split()[0] if rest.strip() else ""
            if not job_id:
                return CommandResult(handled=True, user_message="Uso: /mission pr <id>")
            import subprocess

            from nexo.git_workflow import GitReader, generate_pr_description
            from nexo.redaction import redact_sensitive_text

            job = runtime.job_store.get(job_id)
            view = console_cli.console_diff(runtime, registry, job_id)
            files = [
                str(entry.get("path", ""))
                for entry in (view.get("files", []) if isinstance(view, dict) else [])
                if entry.get("path")
            ]
            profile = getattr(getattr(context, "project_context", None), "profile", None)
            root = getattr(profile, "root_path", None) or "."
            try:
                branch = GitReader(root).current_branch() or "HEAD"
            except (ValueError, OSError, subprocess.SubprocessError):
                branch = "HEAD"
            draft = redact_sensitive_text(
                generate_pr_description(branch=branch, commits=[], changed_files=files, objective=job.objective)
            )
            artifacts_dir = getattr(profile, "artifacts_dir", None)
            saved = ""
            if artifacts_dir:
                target = Path(artifacts_dir) / f"pr_draft_{job_id}.md"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(draft, encoding="utf-8")
                saved = str(target)
            lines = [
                f"Draft de PR generado para {job_id} (local, sin egress).",
                f"- rama: {branch} | archivos: {len(files)}",
                f"- guardado en: {saved}" if saved else "- (sin artifacts_dir; draft solo en pantalla)",
                "",
                draft,
                "",
                "Envio real: requiere el conector GitHub gated (opt-in) y aprobacion explicita.",
            ]
            return CommandResult(handled=True, user_message="\n".join(lines))
    except (KeyError, FileNotFoundError):
        return CommandResult(handled=True, user_message=f"Mision no encontrada: {rest.strip()}")
    except (PermissionError, ValueError) as exc:
        return CommandResult(handled=True, user_message=f"Error: {exc}")

    return CommandResult(handled=True, user_message=mission_help())


def handle_resume_command(user_input: str, context: CommandContext) -> CommandResult:
    runtime = context.agent_runtime
    parts = user_input.split()
    if runtime is None:
        return CommandResult(handled=True, user_message="Runtime de misiones no disponible.")
    if len(parts) != 2:
        return CommandResult(handled=True, user_message="Uso: /resume <job_id>")
    try:
        job = runtime.resume_job(parts[1])
    except (FileNotFoundError, KeyError, ValueError, TimeoutError) as exc:
        from nexo.redaction import redact_sensitive_text

        return CommandResult(
            handled=True, user_message=f"No pude reanudar la mision: {redact_sensitive_text(str(exc), 300)}"
        )
    return CommandResult(
        handled=True,
        user_message=f"Mision reanudada: {job.job_id}. Lista para el siguiente tick del runtime.",
        memory_note=f"Se solicito resume para {job.job_id}.",
    )
