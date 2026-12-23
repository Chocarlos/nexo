from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import requests

from nexo.cloud_license_gate import cloud_profiles_block_reason
from nexo.command_catalog import render_public_command_help
from nexo.commands.base import CommandContext, CommandPlugin, CommandResult
from nexo.commands.compact_commands import handle_compact_command
from nexo.commands.doctor_rendering import handle_doctor_command
from nexo.commands.key_commands import handle_keys_command, key_backend_label
from nexo.commands.legacy_redirect import LegacyRedirectPlugin
from nexo.commands.license_commands import handle_license_command
from nexo.commands.mission_commands import handle_mission_command, handle_resume_command
from nexo.commands.model_commands import handle_model_benchmark
from nexo.commands.model_rendering import (
    doctor_model_backend_lines,
    inline_active_model,
    profile_target_alias,
    provider_title,
    render_model_doctor,
    render_model_status,
)
from nexo.commands.scope_commands import (
    handle_filesystem_tool_command,
    handle_permissions_command,
    handle_working_directory_command,
)
from nexo.commands.shared import CommandSharedMixin, safe_ollama_status
from nexo.commands.status_rendering import (
    dream_status_summary,
    global_effort_default,
    handle_dream_status,
    handle_tool_status,
    operational_status_inline,
    project_effort_default,
    render_runtime_operator_panel,
)
from nexo.egress_policy import is_privacy_strict
from nexo.intent_classifier import PUBLIC_CONTROL_COMMANDS
from nexo.model_config_manager import parse_advanced_value
from nexo.models import is_cloud_egress_profile
from nexo.post_patch import PostPatchVerifier
from nexo.project_instructions import create_nexo_instructions, instruction_priority_text


@dataclass
class BuiltinCommandPlugin(CommandSharedMixin, CommandPlugin):
    """Public command surface for Nexo's normal product mode."""

    def handle(self, user_input: str, context: CommandContext) -> CommandResult:
        normalized = self._normalize(user_input)
        strict_match = self._matches_strict_confirmation(normalized, context)

        if strict_match == "action":
            if not context.pending_action:
                return CommandResult(handled=True, user_message="No hay ninguna accion pendiente para confirmar.")
            result = context.shell_runner.execute(context.pending_action)
            rendered = result.render(context.max_command_output_chars)
            return CommandResult(
                handled=True,
                user_message=rendered,
                memory_note=f"Se aprobo y ejecuto una accion local: {result.command_text}",
                context_note=rendered,
                clear_pending_action=True,
            )

        if strict_match == "patch":
            return self._apply_pending_patch(context, confirmation_token=user_input)

        if normalized in {"/help", "help", "ayuda comandos", "comandos disponibles"}:
            return CommandResult(
                handled=True,
                user_message=self._help_text(),
                memory_note="Se mostro la ayuda publica minima.",
            )

        if normalized == "/resume" or normalized.startswith("/resume "):
            return handle_resume_command(user_input.strip(), context)

        if normalized == "/cancel":
            return self._cancel(context)

        # /deny (y /deny-cloud) rechazan la aprobacion pendiente -- en particular el
        # preview de cloud fallback (RISK-001). Reusa el mismo camino que /cancel,
        # que ya enruta a reject_approval para approvals de cloud. No degrada a local
        # automaticamente: bloquea limpiamente con razon (degrade-to-local no impl.).
        if normalized in {"/deny", "/deny-cloud", "/reject"} or normalized.startswith(("/deny ", "/deny-cloud ")):
            return self._cancel(context)

        if normalized == "/approve":
            return self._approve_pending(context)

        if normalized.startswith("/approve "):
            return self._approve_job(normalized.split(maxsplit=1)[1], context)

        if normalized.startswith("/effort"):
            return self._effort(normalized, context)

        if normalized == "/permissions" or normalized.startswith("/permissions "):
            return handle_permissions_command(user_input.strip(), context)

        if normalized in {
            "/working-directories",
            "/add-working-directory",
            "/open-as-project",
        } or normalized.startswith(("/add-working-directory ", "/open-as-project ")):
            return handle_working_directory_command(user_input.strip(), context)

        if normalized in {"/tools", "/tool status", "/tools status", "/tools doctor"}:
            return self._tool_status(context)

        if normalized in {
            "/roots",
            "/tool",
            "/search-files",
            "/read-file",
            "/cancel-search",
            "/approve-tool",
            "/deny-tool",
        } or normalized.startswith(
            (
                "/search-files ",
                "/read-file ",
                "/cancel-search ",
                "/tool ",
                "/approve-tool ",
                "/deny-tool ",
            )
        ):
            return handle_filesystem_tool_command(user_input.strip(), context)

        if normalized == "/doctor" or normalized.startswith("/doctor "):
            return self._doctor(context, normalized)

        if normalized == "/init":
            return self._init(context)

        if normalized == "/dream-status":
            return self._dream_status(context)

        if normalized == "/status":
            return self._status_snapshot(context)

        if normalized == "/model" or normalized.startswith("/model "):
            return self._model_command(user_input.strip(), normalized, context)

        if normalized == "/keys" or normalized.startswith("/keys "):
            return self._keys_command(user_input.strip(), context)

        if normalized == "/license" or normalized.startswith("/license "):
            return handle_license_command(user_input.strip())

        if normalized == "/plugins" or normalized.startswith("/plugins "):
            return self._plugins_command(context)

        if normalized == "/web" or normalized.startswith("/web "):
            from nexo.commands.web_commands import handle_web_command

            return handle_web_command(user_input.strip(), context)

        if normalized == "/skill" or normalized.startswith("/skill "):
            from nexo.commands.skill_commands import handle_skill_command

            return handle_skill_command(user_input.strip(), context)

        if normalized == "/skills" or normalized.startswith("/skills "):
            from nexo.commands.extension_commands import handle_skills_command

            return handle_skills_command(user_input.strip(), context, CommandResult)

        if normalized == "/extras" or normalized.startswith("/extras "):
            from nexo.commands.extension_commands import handle_extras_command

            return handle_extras_command(user_input.strip(), context, CommandResult)

        if normalized == "/worktrees" or normalized.startswith("/worktrees "):
            return self._worktrees_command(user_input.strip(), context)

        if normalized == "/mission" or normalized.startswith("/mission "):
            return self._mission_command(user_input.strip(), normalized, context)

        if normalized == "/mcp" or normalized.startswith("/mcp "):
            return self._mcp_command(user_input.strip(), context)

        if normalized == "/proc" or normalized.startswith("/proc "):
            return self._proc_command(user_input.strip(), context)

        if normalized == "/compact" or normalized.startswith("/compact "):
            return handle_compact_command(user_input.strip(), context)

        # WIRING:P3
        if normalized == "/hooks" or normalized.startswith("/hooks "):
            from nexo.commands.hook_commands import handle_hooks_command

            return handle_hooks_command(user_input.strip(), context)

        # WIRING:P8
        if normalized == "/thread" or normalized.startswith("/thread "):
            from nexo.commands.thread_commands import handle_thread_command

            return handle_thread_command(user_input.strip(), context)

        return CommandResult(handled=False)

    def _cancel(self, context: CommandContext) -> CommandResult:
        synthetic_job_id = self._synthetic_job_approval_id(context.pending_action)
        if synthetic_job_id and context.agent_runtime:
            try:
                rejected = context.agent_runtime.reject_approval(
                    synthetic_job_id, reason="approval cancelado por usuario"
                )
            except (FileNotFoundError, ValueError) as exc:
                return CommandResult(handled=True, user_message=f"No pude cancelar la aprobacion pendiente: {exc}")
            return CommandResult(
                handled=True,
                user_message=f"Aprobacion cancelada: {rejected.job_id} -> {rejected.status}",
                memory_note=f"Se cancelo la aprobacion pendiente del job {rejected.job_id}.",
                clear_pending_action=True,
            )
        return self._cancel_pending_or_active(context)

    def _effort(self, normalized: str, context: CommandContext) -> CommandResult:
        parts = normalized.split()
        if len(parts) == 1:
            current = context.reasoning_effort_override or "sin override"
            project_default = ""
            if context.operational_memory:
                project_default = context.operational_memory.snapshot().preferences.preferred_effort
            global_default = self._global_effort_default(context)
            return CommandResult(
                handled=True,
                user_message=(
                    f"Override de effort actual: {current}. "
                    f"Default de proyecto: {project_default or 'sin default'}. "
                    f"Default global: {global_default or 'sin default'}."
                ),
            )
        level = parts[1]
        if level not in {"none", "low", "medium", "high", "xhigh"}:
            return CommandResult(
                handled=True,
                user_message="Nivel invalido. Usa: none, low, medium, high o xhigh.",
            )
        scope = "turn"
        if "--global" in parts or "global" in parts or "globalmente" in parts:
            scope = "global"
        elif "--project" in parts or "project" in parts or "proyecto" in parts:
            scope = "project"
        if scope == "global":
            manager = getattr(context, "user_config_manager", None)
            if manager is None:
                return CommandResult(
                    handled=True,
                    user_message="No pude guardar default global: UserConfigManager no disponible.",
                )
            manager.set_default_reasoning_effort(level)
            return CommandResult(
                handled=True,
                user_message=f"reasoning_effort={level} guardado como default global.",
                memory_note=f"Default global reasoning_effort={level}.",
            )
        if scope == "project":
            if not context.operational_memory:
                return CommandResult(
                    handled=True,
                    user_message="No pude guardar default de proyecto: OperationalMemory no disponible.",
                )
            context.operational_memory.set_preferred_effort(level)
            return CommandResult(
                handled=True,
                user_message=f"reasoning_effort={level} guardado como default del proyecto.",
                memory_note=f"Default de proyecto reasoning_effort={level}.",
            )
        return CommandResult(
            handled=True,
            user_message=f"Se forzara reasoning_effort={level} en el siguiente turno.",
            memory_note=f"Override temporal de reasoning_effort configurado: {level}.",
            reasoning_effort_override=level,
        )

    @staticmethod
    def _post_patch_verifier(context: CommandContext) -> PostPatchVerifier:
        from nexo.validator import ResponseValidator

        validator = ResponseValidator(
            project_context=context.project_context,
            inventory=context.inventory,
            patcher=context.patcher,
            safety_monitor=context.safety_monitor,
        )
        return PostPatchVerifier(
            inventory=context.inventory,
            validator=validator,
            shell_runner=context.shell_runner,
            activity_logger=context.activity_logger,
        )

    def _doctor(self, context: CommandContext, normalized: str = "/doctor") -> CommandResult:
        return handle_doctor_command(
            context,
            normalized,
            ollama_status=self._ollama_status,
            doctor_model_backend_lines=self._doctor_model_backend_lines,
            cloud_status=self._cloud_status,
            dream_status_summary=self._dream_status_summary,
            plugin_status=self._plugin_status,
        )

    def _init(self, context: CommandContext) -> CommandResult:
        try:
            target = create_nexo_instructions(context.project_context.profile.root_path)
        except FileExistsError as exc:
            return CommandResult(
                handled=True,
                user_message=(
                    f"{exc}\n"
                    f"Prioridad de instrucciones: {instruction_priority_text()}\n"
                    f"Archivo existente: {context.project_context.profile.root_path / 'NEXO.md'}"
                ),
            )
        rendered = "\n".join(
            [
                f"NEXO.md creado: {target}",
                f"Prioridad de instrucciones: {instruction_priority_text()}",
                "NEXO.md contiene reglas humanas versionables; operational_memory.json y system_card.md siguen separados.",
            ]
        )
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se inicializo NEXO.md para instrucciones versionables del proyecto.",
            context_note=rendered,
        )

    def _status_snapshot(self, context: CommandContext) -> CommandResult:
        pipeline_snapshot = context.pipeline.runtime_snapshot() if context.pipeline else {}
        read_cache_entries = int(pipeline_snapshot.get("read_cache_entries", 0) or 0)
        deep_analysis_cached = bool(pipeline_snapshot.get("deep_analysis_cached", False))
        deep_age_seconds = pipeline_snapshot.get("deep_analysis_cache_age_seconds")
        plan_counts = pipeline_snapshot.get("plan_approval_counts", {}) or {}
        plan_text = (
            ", ".join(f"{kind}:{count}" for kind, count in sorted(plan_counts.items())[:3]) if plan_counts else "0"
        )
        deep_cache_text = (
            f"warm ({deep_age_seconds}s)" if deep_analysis_cached and deep_age_seconds is not None else "cold"
        )
        profile = context.learning_runtime.refresh().profile if context.learning_runtime else None
        risk_text = self._risk_status_line(profile)
        drift_paths = context.context_drift.check_drift() if context.context_drift else ()
        drift_text = "ninguno"
        if drift_paths:
            drift_text = ", ".join(drift_paths[:2])
            if len(drift_paths) > 2:
                drift_text += ", ..."
        workflow_rows = context.workflow_store.read_all()[-80:] if context.workflow_store else []
        pending_plan_rows = sum(1 for row in workflow_rows if row.get("plan_approval_required"))
        task_text = self._task_status_line(context)
        runtime_snapshot = context.agent_runtime.get_status() if context.agent_runtime else None
        runtime_text = self._runtime_status_line(runtime_snapshot)
        runtime_detail = self._runtime_agent_detail(context)
        operator_detail = self._runtime_operator_panel(runtime_snapshot)
        pending_text = f"patch={'si' if context.pending_patch else 'no'}, plan={'si' if context.pending_plan else 'no'}"
        tool_inline = self._operational_status_inline(context)
        rendered = "\n".join(
            [
                "Estado del sistema",
                f"- Turnos: {context.session_turn_count} | Modo: {context.current_mode} | Workspace: {context.project_context.profile.root_path}",
                f"- Tarea: {task_text}",
                f"- Runtime: {runtime_text} | {runtime_detail} | Pendientes: {pending_text} | {tool_inline}",
                *operator_detail,
                (
                    f"- Reasoning: show={'on' if context.show_reasoning else 'off'}, "
                    f"override={context.reasoning_effort_override or 'none'}, "
                    f"project_default={self._project_effort_default(context) or 'none'}, "
                    f"global_default={self._global_effort_default(context) or 'none'}"
                ),
                f"- Cache pipeline: lecturas={read_cache_entries}, deep={deep_cache_text}",
                f"- Riesgo activo: {risk_text}",
                f"- Drift: {drift_text}",
                f"- Plan approval: sesion={plan_text} | trazas={pending_plan_rows}",
                (
                    f"- Auto Dream: due={'si' if (context.dream_status or {}).get('due') else 'no'} "
                    f"| motivos={', '.join(str(item) for item in ((context.dream_status or {}).get('reasons', []) or [])) or 'ninguno'} "
                    f"| Embeddings: {context.embedding_status or 'sin diagnostico'} "
                    f"| Modelo activo: {self._inline_active_model(context)} "
                    f"| Modelos: {context.model_status or 'sin diagnostico'}"
                ),
            ]
        )
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se consulto el snapshot operativo de la sesion.",
            context_note=rendered,
        )

    @staticmethod
    def _help_text() -> str:
        return (
            "Nexo funciona por objetivos naturales.\n\n"
            "Ejemplos:\n"
            '- "Revisa este modulo y corrige lo seguro."\n'
            '- "Arregla este error y valida con tests."\n'
            '- "Crea el modulo de cache con sus tests."\n'
            '- "Analiza el repo y dime que falta para beta."\n\n'
            "Comandos disponibles:\n"
            f"{render_public_command_help()}\n"
            "CLI: nexo doctor --json o nexo doctor --strict para tooling/CI.\n"
        )

    @staticmethod
    def _plugins_command(context: CommandContext) -> CommandResult:
        from pathlib import Path

        from nexo.plugin_catalog import discover_plugin_catalog

        root = getattr(getattr(context, "project_context", None), "root_path", None) or Path.cwd()
        catalog = discover_plugin_catalog(Path(root))
        entries = list(catalog.get("entries", []) or [])
        summary_raw = catalog.get("summary")
        summary = summary_raw if isinstance(summary_raw, dict) else {}
        lines = [
            "Plugins locales",
            f"- workspace: {catalog.get('workspace', '')}",
            f"- workspace opt-in: {'si' if catalog.get('workspace_plugins_enabled') else 'no'}",
            f"- allowlist activa: {'si' if catalog.get('allowlist_active') else 'no'}",
            (
                f"- total={summary.get('total', 0)} habilitados={summary.get('load_enabled', 0)} "
                f"invalidos={summary.get('invalid', 0)} cuarentena={summary.get('quarantined', 0)}"
            ),
        ]
        if not entries:
            lines.append("- Sin plugins descubiertos en nexo_plugins/ (o chatbot_plugins/) ni NEXO_COMMAND_PLUGINS.")
        for entry in entries[:20]:
            commands = ", ".join(str(item) for item in entry.get("commands", []) or []) or "sin comandos"
            status = str(entry.get("status", "unknown"))
            name = str(entry.get("name") or entry.get("id") or "plugin")
            lines.append(f"- {name} {entry.get('version', '')} [{status}] {commands}")
            reason = str(entry.get("reason", "") or "")
            if reason:
                lines.append(f"  razon: {reason}")
        diagnostics = getattr(context, "command_plugin_diagnostics", ()) or ()
        if diagnostics:
            lines.append("Diagnosticos de carga:")
            lines.extend(f"- {item}" for item in diagnostics[:10])
        return CommandResult(
            handled=True,
            user_message="\n".join(lines),
            memory_note="Se consulto el catalogo local de plugins.",
        )

    @staticmethod
    def _worktrees_command(raw_input: str, context: CommandContext) -> CommandResult:
        from pathlib import Path

        from nexo.git_workflow import GitReader, plan_managed_worktree_add, plan_managed_worktree_remove
        from nexo.shell_runner import PendingAction

        root = getattr(getattr(context, "project_context", None), "root_path", None) or Path.cwd()
        parts = str(raw_input or "").strip().split()
        subcommand = parts[1].lower() if len(parts) >= 2 else "list"
        if subcommand in {"create", "add", "fork"}:
            if len(parts) < 3:
                return CommandResult(
                    handled=True,
                    user_message="Uso: /worktrees create <branch> [base_ref]",
                )
            try:
                plan = plan_managed_worktree_add(Path(root), parts[2], base_ref=parts[3] if len(parts) >= 4 else "HEAD")
            except ValueError as exc:
                return CommandResult(handled=True, user_message=f"No pude preparar el worktree: {exc}")
            pending = PendingAction(
                description=f"Crear worktree Git gestionado para {plan.branch}",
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
                    "Worktree preparado, pendiente de confirmacion estricta.\n"
                    f"- rama: {plan.branch}\n"
                    f"- name: {plan.name}\n"
                    f"- base: {plan.base_ref}\n"
                    f"- path: {plan.path}\n"
                    f"Usa artifacts.worktree.name={plan.name!r} para ejecutar un job en este worktree.\n"
                    "Escribe exactamente: git worktree"
                ),
                memory_note=f"Se preparo creacion de worktree gestionado para {plan.branch}.",
                pending_action=pending,
            )
        if subcommand in {"remove", "rm", "delete"}:
            if len(parts) < 3:
                return CommandResult(
                    handled=True,
                    user_message="Uso: /worktrees remove <name-or-managed-path>",
                )
            try:
                plan = plan_managed_worktree_remove(Path(root), parts[2])
            except ValueError as exc:
                return CommandResult(handled=True, user_message=f"No pude preparar el cleanup de worktree: {exc}")
            pending = PendingAction(
                description=f"Eliminar worktree Git gestionado {plan.path}",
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
                    "Cleanup de worktree preparado, pendiente de confirmacion estricta.\n"
                    f"- path: {plan.path}\n"
                    "Escribe exactamente: git worktree"
                ),
                memory_note=f"Se preparo cleanup de worktree gestionado {plan.path}.",
                pending_action=pending,
            )
        if subcommand not in {"list", "ls", "status"}:
            return CommandResult(
                handled=True,
                user_message="Uso: /worktrees [list|create <branch> [base_ref]|remove <name-or-managed-path>]",
            )
        try:
            payload = GitReader(Path(root)).worktrees_payload()
        except Exception as exc:
            return CommandResult(
                handled=True,
                user_message=f"Worktrees Git no disponibles: {exc}",
                memory_note="Se intento consultar worktrees Git locales.",
            )
        lines = [
            "Worktrees Git locales",
            f"- total={payload['summary']['total']} current={payload['summary']['current']} detached={payload['summary']['detached']}",
        ]
        for item in payload.get("worktrees", [])[:20]:
            if not isinstance(item, dict):
                continue
            marker = "*" if item.get("current") else "-"
            branch = item.get("branch") or ("detached" if item.get("detached") else "sin rama")
            lines.append(f"{marker} {branch} :: {item.get('path', '')}")
        if not payload.get("worktrees"):
            lines.append("- Sin worktrees detectados.")
        return CommandResult(
            handled=True,
            user_message="\n".join(lines),
            memory_note="Se consultaron worktrees Git locales.",
        )

    def _model_command(self, raw_input: str, normalized: str, context: CommandContext) -> CommandResult:
        if not context.model_caller or not context.model_registry:
            return CommandResult(handled=True, user_message="Configuración de modelos no disponible en este runtime.")
        raw_parts = raw_input.split()
        normalized_parts = normalized.split()
        if len(normalized_parts) == 1 or normalized_parts[1] == "status":
            return CommandResult(
                handled=True,
                user_message=self._render_model_status(context),
                memory_note="Se consultó el estado del runtime de modelos.",
            )
        if normalized_parts[1] == "doctor":
            return CommandResult(
                handled=True,
                user_message=self._render_model_doctor(context),
                memory_note="Se consultó el diagnóstico de backends de modelo.",
            )
        if normalized_parts[1] == "benchmark":
            return self._model_benchmark(context)
        if normalized_parts[1] == "set" and len(normalized_parts) >= 4:
            if normalized_parts[2] == "mode":
                return self._model_set_mode(context, normalized_parts[3])
            if normalized_parts[2] == "backend":
                return self._model_set_backend(context, raw_parts[3] if len(raw_parts) > 3 else normalized_parts[3])
            if normalized_parts[2] == "profile":
                return self._model_set_profile(context, raw_parts[3] if len(raw_parts) > 3 else normalized_parts[3])
        if normalized_parts[1] == "advanced":
            return self._model_advanced(context, raw_parts[2:])
        return CommandResult(
            handled=True,
            user_message=(
                "Uso de /model:\n"
                "- /model\n"
                "- /model status\n"
                "- /model doctor\n"
                "- /model benchmark\n"
                "- /model set mode auto\n"
                "- /model set mode manual\n"
                "- /model set backend local_cpp\n"
                "- /model set profile balanced\n"
                "- /model advanced\n"
                "- /model advanced local_cpp temperature 0.1"
            ),
        )

    def _model_set_mode(self, context: CommandContext, mode: str) -> CommandResult:
        if mode not in {"auto", "manual"}:
            return CommandResult(handled=True, user_message="Modo inválido. Usa auto o manual.")
        manager = context.model_config_manager
        if manager is None:
            return CommandResult(handled=True, user_message="No pude guardar la configuración de modelos.")
        manager.update_selection(mode=mode)
        registry = manager.load_registry()
        if context.model_reload_callback:
            context.model_reload_callback(registry)
        snapshot = context.model_caller.runtime_snapshot()
        return CommandResult(
            handled=True,
            user_message=(
                f"Modo de selección cambiado a {mode}.\n\n" + self._render_model_status(context, snapshot=snapshot)
            ),
            memory_note=f"Se cambió model_selection.mode a {mode}.",
        )

    def _model_set_backend(self, context: CommandContext, alias: str) -> CommandResult:
        if alias not in context.model_registry.aliases():
            return CommandResult(handled=True, user_message=f"Backend desconocido: {alias}")
        if is_cloud_egress_profile(context.model_registry.resolve(alias)):
            block_reason = cloud_profiles_block_reason()
            if block_reason:
                return CommandResult(
                    handled=True,
                    user_message=f"No se cambia a {alias}: cloud_profiles requiere licencia ({block_reason}).",
                )
        manager = context.model_config_manager
        if manager is None:
            return CommandResult(handled=True, user_message="No pude guardar la configuración de modelos.")
        manager.update_selection(mode="manual", default_backend=alias)
        registry = manager.load_registry()
        if context.model_reload_callback:
            context.model_reload_callback(registry)
        snapshot = context.model_caller.runtime_snapshot(requested_alias=alias)
        active = snapshot.get("active", {}) if isinstance(snapshot, dict) else {}
        profile = context.model_registry.resolve(alias)
        endpoint = profile.base_url or "n/a"
        profile_name = profile.performance_profile or "default"
        return CommandResult(
            handled=True,
            user_message=(
                f"Backend por defecto cambiado a {self._provider_title(profile.provider)}.\n\n"
                "Modo:\n"
                f"- {snapshot.get('selection', {}).get('mode', 'manual')}\n\n"
                "Backend activo:\n"
                f"- {active.get('alias', alias)}\n\n"
                "Endpoint:\n"
                f"- {endpoint}\n\n"
                "Perfil:\n"
                f"- {profile_name}\n\n"
                "Si llama.cpp no responde, Nexo usará fallback solo si `allow_runtime_switching` está activo."
            ),
            memory_note=f"Se cambió model_selection.default_backend a {alias}.",
        )

    def _model_set_profile(self, context: CommandContext, profile_name: str) -> CommandResult:
        manager = context.model_config_manager
        if manager is None:
            return CommandResult(handled=True, user_message="No pude guardar la configuración de modelos.")
        target_alias = self._profile_target_alias(context)
        if target_alias not in context.model_registry.aliases():
            return CommandResult(
                handled=True, user_message=f"No encontré el backend objetivo para el perfil: {target_alias}"
            )
        manager.update_profile(target_alias, {"performance_profile": profile_name, "enabled": True})
        registry = manager.load_registry()
        if context.model_reload_callback:
            context.model_reload_callback(registry)
        return CommandResult(
            handled=True,
            user_message=f"Perfil de rendimiento actualizado para {target_alias}: {profile_name}.",
            memory_note=f"Se actualizó performance_profile de {target_alias} a {profile_name}.",
        )

    def _model_advanced(self, context: CommandContext, args: list[str]) -> CommandResult:
        manager = context.model_config_manager
        if manager is None:
            return CommandResult(handled=True, user_message="No pude guardar la configuración de modelos.")
        if not args:
            alias = self._profile_target_alias(context)
            profile = context.model_registry.resolve(alias)
            rendered = json.dumps(
                {
                    "alias": alias,
                    "advanced": dict(profile.advanced),
                    "max_context_tokens": profile.max_context_tokens,
                    "reserved_reasoning_tokens": profile.reserved_reasoning_tokens,
                    "max_output_tokens": profile.max_output_tokens,
                    "performance_profile": profile.performance_profile,
                },
                ensure_ascii=False,
                indent=2,
            )
            return CommandResult(handled=True, user_message=rendered)
        if len(args) < 3:
            return CommandResult(
                handled=True,
                user_message="Uso: /model advanced <alias> <campo> <valor>",
            )
        alias, key = args[0], args[1]
        raw_value = " ".join(args[2:])
        if alias not in context.model_registry.aliases():
            return CommandResult(handled=True, user_message=f"Backend desconocido: {alias}")
        value = parse_advanced_value(raw_value)
        direct_fields = {
            "max_context_tokens",
            "reserved_reasoning_tokens",
            "max_output_tokens",
            "performance_profile",
            "base_url",
            "enabled",
            "model",
            "prompt_profile",
        }
        if key in direct_fields:
            manager.update_profile(alias, {key: value})
        else:
            manager.update_advanced(alias, key, value)
        registry = manager.load_registry()
        if context.model_reload_callback:
            context.model_reload_callback(registry)
        return CommandResult(
            handled=True,
            user_message=f"Configuración avanzada actualizada para {alias}.",
            memory_note=f"Se actualizó el campo avanzado {key} de {alias}.",
        )

    def _model_benchmark(self, context: CommandContext) -> CommandResult:
        return handle_model_benchmark(context)

    def _keys_command(self, raw_input: str, context: CommandContext) -> CommandResult:
        return handle_keys_command(raw_input, context)

    @staticmethod
    def _keys_backend_label(store) -> str:
        return key_backend_label(store)

    def _mission_command(self, user_input: str, normalized: str, context: CommandContext) -> CommandResult:
        del normalized
        return handle_mission_command(user_input, context)

    def _mcp_command(self, user_input: str, context: CommandContext) -> CommandResult:
        from nexo.commands.mcp_commands import handle_mcp_command

        return handle_mcp_command(user_input, context)

    def _proc_command(self, user_input: str, context: CommandContext) -> CommandResult:
        from nexo.commands.proc_commands import handle_proc_command

        return handle_proc_command(user_input, context)

    def _tool_status(self, context: CommandContext) -> CommandResult:
        return handle_tool_status(context)

    @staticmethod
    def _operational_status_inline(context: CommandContext) -> str:
        return operational_status_inline(context)

    @staticmethod
    def _project_effort_default(context: CommandContext) -> str:
        return project_effort_default(context)

    @staticmethod
    def _global_effort_default(context: CommandContext) -> str:
        return global_effort_default(context)

    def _render_model_status(self, context: CommandContext, *, snapshot: dict[str, object] | None = None) -> str:
        return render_model_status(context, snapshot=snapshot)

    def _render_model_doctor(self, context: CommandContext) -> str:
        return render_model_doctor(context)

    def _doctor_model_backend_lines(self, context: CommandContext) -> list[str]:
        return doctor_model_backend_lines(context)

    def _inline_active_model(self, context: CommandContext) -> str:
        return inline_active_model(context)

    @staticmethod
    def _provider_title(provider: str) -> str:
        return provider_title(provider)

    @staticmethod
    def _profile_target_alias(context: CommandContext) -> str:
        return profile_target_alias(context)

    @staticmethod
    def _dream_status(context: CommandContext) -> CommandResult:
        return handle_dream_status(context)

    @staticmethod
    def _dream_status_summary(status: dict[str, object] | None) -> str:
        return dream_status_summary(status)

    @staticmethod
    def _synthetic_job_approval_id(pending_action) -> str:
        if pending_action is None:
            return ""
        origin = str(getattr(pending_action, "origin", "") or "")
        if origin.startswith("agent_runtime:"):
            return origin.split(":", 1)[1].strip()
        return ""

    @staticmethod
    def _approve_pending_action_via_runtime() -> bool:
        return True

    @staticmethod
    def _runtime_operator_panel(snapshot) -> list[str]:
        return render_runtime_operator_panel(snapshot)

    @staticmethod
    def _ollama_status() -> str:
        return safe_ollama_status(requester=requests.get)

    @staticmethod
    def _cloud_status() -> str:
        from nexo.credentials import default_credential_store

        if is_privacy_strict():
            return "bloqueado por privacy_strict"
        for variable in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            if os.getenv(variable, "").strip():
                return f"credenciales detectadas en {variable} (entorno)"
        try:
            stored = default_credential_store().list_names()
        except Exception:
            stored = ()
        if stored:
            return f"credenciales en store seguro: {', '.join(stored[:4])}"
        return "sin credenciales (usa variables de entorno o /keys set)"

    @staticmethod
    def _plugin_status(diagnostics: tuple[str, ...]) -> str:
        if not diagnostics:
            return "sin errores"
        quarantined = [item for item in diagnostics if "cuarentena" in item.lower()]
        if quarantined:
            return f"Plugins en cuarentena: {len(quarantined)}"
        return f"{len(diagnostics)} advertencia(s)"


@dataclass
class LocalCommandHandler:
    plugins: list[CommandPlugin] = field(default_factory=list)
    load_errors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        configured: list[CommandPlugin] = [BuiltinCommandPlugin()]
        configured.extend(self.plugins)
        self.plugins = configured

    @classmethod
    def discover(
        cls,
        workspace_path,
        *,
        explicit_specs: tuple[str, ...] = (),
        load_workspace_plugins: bool = False,
    ) -> LocalCommandHandler:
        from nexo.commands.loader import discover_command_plugins

        plugins, load_errors = discover_command_plugins(
            workspace_path,
            explicit_specs=explicit_specs,
            load_workspace_plugins=load_workspace_plugins,
        )
        return cls(plugins=plugins, load_errors=load_errors)

    def try_handle(self, user_input: str, context: CommandContext, *, allow_legacy: bool = False) -> CommandResult:
        del allow_legacy
        normalized = BuiltinCommandPlugin._normalize(user_input)
        for plugin in self.plugins:
            result = plugin.handle(user_input, context)
            if result.handled:
                return result
        if self._is_hidden_command(normalized):
            return LegacyRedirectPlugin().handle(user_input, context)
        return CommandResult(handled=False)

    @staticmethod
    def _command_name(normalized: str) -> str:
        return normalized.split(maxsplit=1)[0] if normalized.startswith("/") else ""

    def _is_hidden_command(self, normalized: str) -> bool:
        name = self._command_name(normalized)
        if not name:
            return False
        if name in PUBLIC_CONTROL_COMMANDS:
            return False
        return True
