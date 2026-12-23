from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from nexo.agent_actions import ACTION_TYPES, AgentAction, AgentActionParser
from nexo.job_memory import JobWorkingMemory
from nexo.job_model_routing import model_alias_for_job
from nexo.jobs import AgentJob, attached_context_block
from nexo.llm_json import call_json_model_with_retries

_PATH_HINT_RE = re.compile(r"(?P<path>[A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*(?:[/\\]|\.py|\.md))")
_PYTHON_COMMAND_RE = re.compile(
    r"\b(?P<exe>python|py)[ \t]+(?P<script>[A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.py)"
    r"(?P<args>(?:[ \t]+[-A-Za-z0-9_./\\:=]+)*)",
    re.IGNORECASE,
)
_FILE_NAME_RE = re.compile(r"\b(?P<name>[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,12})\b")


@dataclass(frozen=True)
class JobPlan:
    actions: tuple[AgentAction, ...]
    rationale: str
    confidence: float
    requires_approval: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "actions": [action.to_dict() for action in self.actions],
            "rationale": self.rationale,
            "confidence": self.confidence,
            "requires_approval": self.requires_approval,
        }


@dataclass(frozen=True)
class JobPlannerResult:
    status: str
    plan: JobPlan | None
    raw_response: str
    errors: tuple[str, ...] = ()
    estimated_tokens: int = 0
    attempts: int = 0
    fallback_applied: bool = False
    fallback_reason: str = ""


class JobPlanner:
    def __init__(
        self,
        model_caller=None,
        inventory=None,
        action_parser: AgentActionParser | None = None,
        prompt_composer=None,
        activity_logger=None,
        *,
        model_alias: str = "local_fast",
    ) -> None:
        self.model_caller = model_caller
        self.inventory = inventory
        self.action_parser = action_parser or AgentActionParser()
        self.prompt_composer = prompt_composer
        self.activity_logger = activity_logger
        self.model_alias = model_alias

    def plan(
        self,
        job: AgentJob,
        *,
        working_memory: JobWorkingMemory | None = None,
        max_actions: int = 6,
        max_json_retries: int = 2,
    ) -> JobPlannerResult:
        if self.model_caller is None:
            return self._fallback_result(job, reason="planner_model_unavailable")
        messages = self._messages(job, working_memory=working_memory, max_actions=max_actions)
        try:
            json_result = call_json_model_with_retries(
                model_caller=self.model_caller,
                messages=messages,
                model_alias=model_alias_for_job(job, self.model_alias),
                task_reason="agent_planning",
                max_retries=max_json_retries,
            )
            raw_text = json_result.raw_response
        except Exception as exc:
            return self._fallback_result(job, reason=f"planner_model_error: {exc}")
        if json_result.payload is None:
            return self._fallback_result(
                job,
                reason="planner_invalid_json",
                raw_response=raw_text,
                errors=("planner_invalid_json", *json_result.errors),
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        payload = json_result.payload
        if not isinstance(payload, dict):
            return self._fallback_result(
                job,
                reason="planner_payload_not_object",
                raw_response=raw_text,
                errors=("planner_payload_not_object",),
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        raw_actions = payload.get("actions", [])
        if not isinstance(raw_actions, list) or not raw_actions:
            return self._fallback_result(
                job,
                reason="planner_empty_actions",
                raw_response=raw_text,
                errors=("planner_empty_actions",),
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        try:
            actions = tuple(self.action_parser._parse_one(item) for item in raw_actions)
        except ValueError as exc:
            marker = "planner_unknown_action" if "desconocida" in str(exc).lower() else "planner_invalid_action"
            return self._fallback_result(
                job,
                reason=marker,
                raw_response=raw_text,
                errors=(marker, str(exc)),
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        actions = self._harden_actions_for_job(job, actions, max_actions=max_actions)
        plan = JobPlan(
            actions=actions,
            rationale=str(payload.get("rationale", "")),
            confidence=_float_between_zero_and_one(payload.get("confidence", 0.0)),
            requires_approval=_actions_require_preapproval(actions),
        )
        return JobPlannerResult(
            status="PASS",
            plan=plan,
            raw_response=raw_text,
            estimated_tokens=json_result.estimated_tokens,
            attempts=json_result.attempts,
        )

    def _fallback_result(
        self,
        job: AgentJob,
        *,
        reason: str,
        raw_response: str = "",
        errors: tuple[str, ...] = (),
        estimated_tokens: int = 0,
        attempts: int = 0,
    ) -> JobPlannerResult:
        fallback_actions = self._fallback_actions(job)
        if not fallback_actions:
            return JobPlannerResult(
                status="BLOCKED",
                plan=None,
                raw_response=raw_response,
                errors=errors or (reason,),
                estimated_tokens=estimated_tokens,
                attempts=attempts,
            )
        plan = JobPlan(
            actions=fallback_actions,
            rationale=f"Fallback deterministico aplicado: {reason}",
            confidence=0.25,
            requires_approval=False,
        )
        return JobPlannerResult(
            status="PASS",
            plan=plan,
            raw_response=raw_response,
            errors=errors or (reason,),
            estimated_tokens=estimated_tokens,
            attempts=attempts,
            fallback_applied=True,
            fallback_reason=reason,
        )

    def _fallback_actions(self, job: AgentJob) -> tuple[AgentAction, ...]:
        objective = f"{job.objective}\n{job.input_query}".lower()
        target_paths = self._target_paths_for_job(job)
        explicit_command = self._explicit_python_command(job)
        raw_expected = job.artifacts.get("expected_actions", ())
        expected_actions = {
            str(item) for item in raw_expected if isinstance(raw_expected, (list, tuple, set)) and str(item).strip()
        }
        global_search = "search_files" in expected_actions
        actions: list[AgentAction] = []
        if global_search:
            actions.append(
                AgentAction(
                    action_type="search_files",
                    args={"query": _global_file_query(job), "mode": "auto"},
                )
            )
        else:
            actions.extend(
                [
                    AgentAction(action_type="inspect_project"),
                    AgentAction(
                        action_type="retrieve_context",
                        args={"query": job.objective or job.input_query, "max_chunks": 6},
                    ),
                ]
            )
        if target_paths and not global_search:
            actions.append(
                AgentAction(
                    action_type="read_many_files",
                    args={"paths": list(target_paths[:12])},
                )
            )
        elif not global_search and any(
            token in objective for token in ("archivo", "file", ".py", ".js", ".ts", "router", "readme", "test")
        ):
            actions.append(
                AgentAction(
                    action_type="search_repo",
                    args={"query": job.objective or job.input_query},
                )
            )
        if any(token in objective for token in ("test", "tests", "fix", "arregla", "corrige", "valida")):
            if explicit_command:
                actions.append(
                    AgentAction(
                        action_type="run_tests",
                        args={"command": explicit_command},
                        risk_class="SANDBOX",
                    )
                )
            elif not any(token in objective for token in ("fix", "arregla", "corrige", "soluciona", "resolver")):
                actions.append(AgentAction(action_type="run_tests", risk_class="SANDBOX"))
        return tuple(actions[:4])

    def _harden_actions_for_job(
        self,
        job: AgentJob,
        actions: tuple[AgentAction, ...],
        *,
        max_actions: int,
    ) -> tuple[AgentAction, ...]:
        target_paths = self._target_paths_for_job(job)
        explicit_command = self._explicit_python_command(job)
        hardened: list[AgentAction] = []
        if target_paths and not _actions_read_targets(actions, target_paths):
            hardened.append(AgentAction(action_type="read_many_files", args={"paths": list(target_paths[:12])}))
        for action in actions:
            if explicit_command and action.action_type in {"run_safe_command", "run_read_only_command"}:
                if _command_arg(action) == explicit_command.replace("\\", "/").strip():
                    continue
            if (
                explicit_command
                and action.action_type == "run_tests"
                and not _actions_run_command([action], explicit_command)
            ):
                continue
            if target_paths and action.action_type in {"propose_patch", "apply_patch", "repair_patch"}:
                # A first-pass planner may guess a patch before reading the concrete
                # target files. Defer writes to the reactive decider after evidence.
                continue
            hardened.append(action)
        if explicit_command and not _actions_run_command(hardened, explicit_command):
            hardened.append(
                AgentAction(action_type="run_tests", args={"command": explicit_command}, risk_class="SANDBOX")
            )
        return tuple(hardened[:max_actions])

    def _target_paths_for_job(self, job: AgentJob) -> tuple[str, ...]:
        explicit = _explicit_paths(job)
        expanded: list[str] = []
        for path in explicit:
            expanded.extend(self._expand_target_path(path))
        if expanded:
            return _dedupe_paths(expanded)
        return _dedupe_paths(job.affected_paths)

    def _expand_target_path(self, path: str) -> tuple[str, ...]:
        snapshot = self._inventory_snapshot()
        if snapshot is None:
            return (path,)
        by_path = snapshot.by_path()
        normalized = _normalize_path(path)
        if normalized in by_path and not normalized.endswith("/"):
            return _dedupe_paths((normalized, *self._local_dependencies_for(normalized, by_path)))
        prefix = normalized.rstrip("/") + "/"
        children = [entry.path for entry in snapshot.files if entry.path.startswith(prefix)]
        if not children:
            return (normalized,)
        return tuple(sorted(children, key=_target_sort_key))

    def _local_dependencies_for(self, path: str, by_path: dict[str, object]) -> tuple[str, ...]:
        entry = by_path.get(path)
        dependencies = list(getattr(entry, "dependencies", []) or []) if entry is not None else []
        parent = PurePosixPath(path).parent.as_posix()
        matches: list[str] = []
        for dependency in dependencies:
            suffix = str(dependency).replace(".", "/") + ".py"
            candidates = (f"{parent}/{suffix}", suffix)
            for candidate in candidates:
                if candidate in by_path:
                    matches.append(candidate)
            for candidate in by_path:
                if candidate.endswith("/" + suffix) and candidate.startswith(parent.rstrip("/") + "/"):
                    matches.append(candidate)
        return _dedupe_paths(matches)

    def _inventory_snapshot(self):
        if self.inventory is None:
            return None
        try:
            return self.inventory.refresh()
        except Exception:
            return getattr(self.inventory, "snapshot", None)

    @staticmethod
    def _explicit_python_command(job: AgentJob) -> str:
        text = f"{job.objective}\n{job.input_query}"
        match = _PYTHON_COMMAND_RE.search(text)
        if not match:
            return ""
        command = f"{match.group('exe')} {match.group('script')}{match.group('args') or ''}"
        return command.replace("\\", "/").strip()

    def _messages(
        self,
        job: AgentJob,
        *,
        working_memory: JobWorkingMemory | None,
        max_actions: int,
    ) -> list[dict[str, str]]:
        inventory_summary = self._inventory_summary()
        memory_summary = working_memory.summarize(2400) if working_memory else "Sin memoria de trabajo previa."
        actions = ", ".join(sorted(ACTION_TYPES))
        skill_guidance = ""
        try:
            from pathlib import Path

            from nexo.skills.selector import render_skill_guidance, select_builtin_skills

            project_root = (
                self.inventory.project_context.profile.root_path if self.inventory is not None else Path.cwd()
            )
            explicit_ids = job.artifacts.get("skill_ids", ())
            explicit = tuple(str(item) for item in explicit_ids) if isinstance(explicit_ids, (list, tuple)) else ()
            skill_guidance = render_skill_guidance(
                select_builtin_skills(
                    project_root,
                    job.objective,
                    mode=str(job.artifacts.get("mission_mode", "ANY")),
                    explicit_ids=explicit,
                )
            )
        except (AttributeError, OSError, ValueError):
            skill_guidance = "Skills no disponibles para este planner."
        system = (
            "Eres el JobPlanner de Nexo. Devuelve exclusivamente JSON fenced. "
            "No inventes acciones fuera de la lista permitida. No ejecutes nada. "
            "Planifica la accion registrada que realmente cumple el objetivo y no incluyas flags de aprobacion. "
            "PermissionModePolicy decide en ejecucion si corresponde aprobar, aprobar estrictamente o aplicar "
            "el bypass de Automatico.\n\n"
            f"{skill_guidance}"
        )
        context_block = attached_context_block(job, max_chars=4000)
        user = (
            f"Objetivo: {job.objective}\n"
            f"Input original: {job.input_query}\n"
            f"Kind: {job.kind}\n"
            f"Autonomous: {job.autonomous}\n"
            f"Paths afectados: {', '.join(job.affected_paths) or 'ninguno'}\n\n"
            f"Inventario:\n{inventory_summary}\n\n"
            f"Memoria de trabajo:\n{memory_summary}\n\n"
            f"Acciones disponibles: {actions}\n"
            f"Max actions: {max_actions}\n\n"
            f"{context_block}"
            "Formato:\n"
            "```json\n"
            '{"rationale":"...","confidence":0.0,"requires_approval":false,'
            '"actions":[{"action_type":"read_file","args":{"path":"..."},'
            '"expected_output":"..."}]}\n'
            "```"
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _inventory_summary(self) -> str:
        if self.inventory is None:
            return "Inventario no disponible."
        try:
            if hasattr(self.inventory, "project_summary_text"):
                return str(self.inventory.project_summary_text())[:3000]
            if hasattr(self.inventory, "build_inventory_report"):
                return str(self.inventory.build_inventory_report())[:3000]
        except Exception as exc:
            return f"Inventario no disponible: {exc}"
        return "Inventario no disponible."


def _float_between_zero_and_one(value: object) -> float:
    if not isinstance(value, (str, int, float)):
        return 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, parsed))


def _global_file_query(job: AgentJob) -> str:
    text = f"{job.objective}\n{job.input_query}".strip()
    match = _FILE_NAME_RE.search(text)
    if match:
        return match.group("name")
    stripped = re.sub(
        r"^\s*(?:busca(?:me)?|buscar|encuentra|localiza)\s+(?:(?:el|la|los|las|mis?)\s+)?"
        r"(?:(?:archivo|archivos|fichero|ficheros)\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" \t\r\n?.!")
    return stripped or "*"


def _explicit_paths(job: AgentJob) -> tuple[str, ...]:
    text = f"{job.objective}\n{job.input_query}"
    paths = [_normalize_path(match.group("path")) for match in _PATH_HINT_RE.finditer(text)]
    for match in _PYTHON_COMMAND_RE.finditer(text):
        paths.append(_normalize_path(match.group("script")))
    return _dedupe_paths(path for path in paths if path)


def _normalize_path(path: object) -> str:
    return str(path or "").strip().strip("`'\".,;:()[]{}").replace("\\", "/").lstrip("./")


def _dedupe_paths(paths) -> tuple[str, ...]:
    return tuple(dict.fromkeys(path for path in paths if str(path).strip()))


def _target_sort_key(path: str) -> tuple[int, str]:
    lowered = path.lower()
    name = PurePosixPath(lowered).name
    if name in {"readme.md", "run_checks.py", "check.py"}:
        rank = 0
    elif name.startswith("test_") or "check" in name:
        rank = 1
    elif lowered.endswith(".py"):
        rank = 2
    elif lowered.endswith(".md"):
        rank = 3
    else:
        rank = 4
    return (rank, lowered)


def _actions_read_targets(actions: tuple[AgentAction, ...], target_paths: tuple[str, ...]) -> bool:
    substantive = {path for path in target_paths if not _is_harness_or_doc(path)}
    targets = substantive or set(target_paths)
    for action in actions:
        if action.action_type == "read_many_files":
            paths = tuple(_normalize_path(path) for path in action.args.get("paths", []) or [])
        elif action.action_type == "read_file":
            paths = (_normalize_path(action.args.get("path", "")),)
        else:
            continue
        if targets.intersection(path for path in paths if path):
            return True
    return False


def _actions_run_command(actions: list[AgentAction], command: str) -> bool:
    normalized = command.replace("\\", "/").strip()
    for action in actions:
        if action.action_type != "run_tests":
            continue
        if _command_arg(action) == normalized:
            return True
    return False


def _is_harness_or_doc(path: str) -> bool:
    name = PurePosixPath(path.lower()).name
    return name in {"readme.md", "run_checks.py"} or name.startswith("test_") or name.endswith("_test.py")


def _command_arg(action: AgentAction) -> str:
    return str(action.args.get("command", "")).replace("\\", "/").strip()


def _actions_require_preapproval(actions: tuple[AgentAction, ...]) -> bool:
    for action in actions:
        if action.requires_confirmation:
            return True
        if action.action_type in {"apply_patch", "repair_patch", "rollback_patch"}:
            return True
    return False
