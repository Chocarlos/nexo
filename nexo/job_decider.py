from __future__ import annotations

import json
import re
from dataclasses import dataclass

from nexo.action_contracts import ACTION_KIND_VALUES
from nexo.agent_actions import AgentAction, AgentActionParser
from nexo.job_memory import JobWorkingMemory
from nexo.job_model_routing import model_alias_for_job
from nexo.jobs import AgentJob, attached_context_block
from nexo.llm_json import call_json_model_with_retries, estimate_tokens, estimate_tokens_for_messages
from nexo.llm_providers.base import ToolDefinition
from nexo.redaction import redact_sensitive_text

VALID_DECISION_STATUSES = {"CONTINUE", "COMPLETE", "BLOCKED", "NEED_APPROVAL"}
_PYTHON_COMMAND_RE = re.compile(
    r"\b(?P<exe>python|py)[ \t]+(?P<script>[A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.py)"
    r"(?P<args>(?:[ \t]+[-A-Za-z0-9_./\\:=]+)*)",
    re.IGNORECASE,
)

# Tool nativa de decision (#0220): cuando el provider habla tools, el decisor
# entrega su decision via schema restringido (enum de status y de action_type)
# en lugar de JSON a pulso; la validacion posterior es la misma para ambos
# caminos. Un fallo aqui cae al JSON de siempre (nunca peor que hoy).
SUBMIT_DECISION_TOOL = ToolDefinition(
    name="submit_decision",
    description=(
        "Entrega la decision del siguiente paso de la mision. Usa esta tool en lugar de "
        "escribir JSON a mano; completa los args de cada accion como en el formato de ejemplo."
    ),
    parameters={
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": sorted(VALID_DECISION_STATUSES),
                "description": "CONTINUE con next_actions; COMPLETE con completion_summary; "
                "BLOCKED con blocked_reason; NEED_APPROVAL para pedir confirmacion humana.",
            },
            "rationale": {"type": "string"},
            "next_actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "action_type": {"type": "string", "enum": sorted(ACTION_KIND_VALUES)},
                        "args": {"type": "object"},
                        "expected_output": {"type": "string"},
                    },
                    "required": ["action_type"],
                    "additionalProperties": False,
                },
                "description": "Requerido para CONTINUE/NEED_APPROVAL; 1-4 acciones concretas.",
            },
            "completion_summary": {"type": "string"},
            "blocked_reason": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
)


@dataclass(frozen=True)
class JobDecision:
    status: str
    next_actions: tuple[AgentAction, ...] = ()
    rationale: str = ""
    completion_summary: str = ""
    blocked_reason: str = ""
    raw_response: str = ""
    estimated_tokens: int = 0
    attempts: int = 0
    fallback_applied: bool = False
    fallback_reason: str = ""
    # Evidence tracking for auditable decisions
    evidence_used: tuple[str, ...] = ()
    missing_evidence: tuple[str, ...] = ()
    confidence: float = 0.0
    progress_signal: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "next_actions": [action.to_dict() for action in self.next_actions],
            "rationale": self.rationale,
            "completion_summary": self.completion_summary,
            "blocked_reason": self.blocked_reason,
            "raw_response": redact_sensitive_text(self.raw_response, 6000),
            "estimated_tokens": self.estimated_tokens,
            "attempts": self.attempts,
            "fallback_applied": self.fallback_applied,
            "fallback_reason": self.fallback_reason,
            "evidence_used": list(self.evidence_used),
            "missing_evidence": list(self.missing_evidence),
            "confidence": self.confidence,
            "progress_signal": self.progress_signal,
        }


class JobStepDecider:
    def __init__(
        self,
        model_caller=None,
        action_parser: AgentActionParser | None = None,
        activity_logger=None,
        *,
        model_alias: str = "local_fast",
    ) -> None:
        self.model_caller = model_caller
        self.action_parser = action_parser or AgentActionParser()
        self.activity_logger = activity_logger
        self.model_alias = model_alias

    def decide_next(
        self,
        job: AgentJob,
        working_memory: JobWorkingMemory,
        *,
        max_json_retries: int = 2,
    ) -> JobDecision:
        if self.model_caller is None:
            return self._fallback_decision(job, working_memory, reason="job_decider_unavailable")
        alias = model_alias_for_job(job, self.model_alias)
        messages = self._messages(job, working_memory)
        native = self._decide_with_native_tool(job, working_memory, messages=messages, alias=alias)
        if native is not None:
            return native
        try:
            json_result = call_json_model_with_retries(
                model_caller=self.model_caller,
                messages=messages,
                model_alias=alias,
                task_reason="agent_decision",
                max_retries=max_json_retries,
            )
        except Exception as exc:
            return self._fallback_decision(job, working_memory, reason=f"decider_model_error: {exc}")
        return self._decision_from_payload(
            job,
            working_memory,
            payload=json_result.payload,
            raw_response=json_result.raw_response,
            estimated_tokens=json_result.estimated_tokens,
            attempts=json_result.attempts,
        )

    def _decide_with_native_tool(
        self,
        job: AgentJob,
        working_memory: JobWorkingMemory,
        *,
        messages: list,
        alias: str,
    ) -> JobDecision | None:
        """Camino nativo: tool ``submit_decision`` cuando el provider la habla.

        Devuelve None ante cualquier fallo (provider sin tools, sin tool_call,
        args invalidos) para que el camino JSON con reintentos tome el relevo.
        """
        caller = self.model_caller
        if caller is None:
            return None
        try:
            with caller._registry_lock:  # noqa: SLF001 - mismo patron que el seam del turno
                provider = caller.providers.get(alias)
        except AttributeError:
            return None
        if provider is None or not provider.supports_tools():
            return None
        try:
            result = caller.call_model(
                messages, alias, tools=(SUBMIT_DECISION_TOOL,), task_reason="agent_decision_native"
            )
        except Exception:  # noqa: BLE001 - el camino JSON reintenta; nunca peor que hoy
            return None
        for call in tuple(getattr(result, "tool_calls", ()) or ()):
            if call.name != "submit_decision":
                continue
            args = call.parsed_arguments()
            raw = json.dumps(args, ensure_ascii=False, sort_keys=True)
            decision = self._decision_from_payload(
                job,
                working_memory,
                payload=args,
                raw_response=redact_sensitive_text(raw, 6000),
                estimated_tokens=estimate_tokens_for_messages(messages) + estimate_tokens(raw),
                attempts=1,
            )
            if not decision.fallback_applied:
                return decision
            return None  # args invalidos: que el JSON con reparacion lo intente
        return None

    def _decision_from_payload(
        self,
        job: AgentJob,
        working_memory: JobWorkingMemory,
        *,
        payload: object,
        raw_response: str,
        estimated_tokens: int,
        attempts: int,
    ) -> JobDecision:
        """Valida el payload de decision (nativo o JSON) y endurece las acciones.

        Pipeline unico para ambos caminos: forma, status, next_actions, parseo
        de AgentAction y hardening; cada fallo cae al fallback deterministico.
        """
        if payload is None:
            return self._fallback_decision(
                job,
                working_memory,
                reason="decider_invalid_json",
                raw_response=raw_response,
                estimated_tokens=estimated_tokens,
                attempts=attempts,
            )
        if not isinstance(payload, dict):
            return self._fallback_decision(
                job,
                working_memory,
                reason="decider_payload_not_object",
                raw_response=raw_response,
                estimated_tokens=estimated_tokens,
                attempts=attempts,
            )
        status = str(payload.get("status", "")).strip().upper()
        if status not in VALID_DECISION_STATUSES:
            return self._fallback_decision(
                job,
                working_memory,
                reason="decider_invalid_status",
                raw_response=raw_response,
                estimated_tokens=estimated_tokens,
                attempts=attempts,
            )
        actions: tuple[AgentAction, ...] = ()
        if status in {"CONTINUE", "NEED_APPROVAL"}:
            raw_actions = payload.get("next_actions", [])
            if not isinstance(raw_actions, list) or not raw_actions:
                return self._fallback_decision(
                    job,
                    working_memory,
                    reason="decider_empty_next_actions",
                    raw_response=raw_response,
                    estimated_tokens=estimated_tokens,
                    attempts=attempts,
                )
            try:
                actions = tuple(self.action_parser._parse_one(item) for item in raw_actions)
            except ValueError as exc:
                return self._fallback_decision(
                    job,
                    working_memory,
                    reason=f"decider_invalid_action: {exc}",
                    raw_response=raw_response,
                    estimated_tokens=estimated_tokens,
                    attempts=attempts,
                )
            actions = _harden_next_actions_for_job(job, working_memory, actions)
            if not actions:
                return self._fallback_decision(
                    job,
                    working_memory,
                    reason="decider_empty_next_actions_after_hardening",
                    raw_response=raw_response,
                    estimated_tokens=estimated_tokens,
                    attempts=attempts,
                )
        evidence_used, missing_evidence = _extract_evidence(job, working_memory)
        return JobDecision(
            status=status,
            next_actions=actions,
            rationale=str(payload.get("rationale", "")),
            completion_summary=str(payload.get("completion_summary", "")),
            blocked_reason=str(payload.get("blocked_reason", "")),
            raw_response=raw_response,
            estimated_tokens=estimated_tokens,
            attempts=attempts,
            evidence_used=evidence_used,
            missing_evidence=missing_evidence,
            confidence=float(payload.get("confidence", 0.0) or 0.0),
            progress_signal=_progress_signal(status, working_memory),
        )

    def _fallback_decision(
        self,
        job: AgentJob,
        working_memory: JobWorkingMemory,
        *,
        reason: str,
        raw_response: str = "",
        estimated_tokens: int = 0,
        attempts: int = 0,
    ) -> JobDecision:
        next_actions = self._fallback_actions(job, working_memory)
        if not next_actions:
            return JobDecision(
                status="BLOCKED",
                blocked_reason=reason,
                raw_response=raw_response,
                estimated_tokens=estimated_tokens,
                attempts=attempts,
                fallback_applied=False,
                fallback_reason=reason,
            )
        return JobDecision(
            status="CONTINUE",
            next_actions=next_actions,
            rationale=f"Fallback deterministico aplicado: {reason}",
            blocked_reason="",
            raw_response=raw_response,
            estimated_tokens=estimated_tokens,
            attempts=attempts,
            fallback_applied=True,
            fallback_reason=reason,
        )

    def _fallback_actions(self, job: AgentJob, working_memory: JobWorkingMemory) -> tuple[AgentAction, ...]:
        observation_count = len(working_memory.observations)
        if observation_count == 0:
            return (
                AgentAction(action_type="inspect_project"),
                AgentAction(
                    action_type="retrieve_context", args={"query": job.objective or job.input_query, "max_chunks": 6}
                ),
            )
        if observation_count == 1:
            return (AgentAction(action_type="search_repo", args={"query": job.objective or job.input_query}),)
        objective = f"{job.objective}\n{job.input_query}".lower()
        if any(token in objective for token in ("test", "tests", "fix", "arregla", "corrige", "valida")):
            explicit_command = _explicit_python_command(job)
            if explicit_command and _failed_command_since_last_write(working_memory, explicit_command):
                return (
                    AgentAction(
                        action_type="search_repo",
                        args={"query": f"reparar fallos de {explicit_command} {job.objective or job.input_query}"},
                    ),
                )
            if explicit_command:
                return (
                    AgentAction(
                        action_type="run_tests",
                        args={"command": explicit_command},
                        risk_class="SANDBOX",
                    ),
                )
            return (AgentAction(action_type="run_tests", risk_class="SANDBOX"),)
        return (AgentAction(action_type="final_report", args={"body": "Continuar con cierre por fallback seguro."}),)

    @staticmethod
    def _messages(job: AgentJob, working_memory: JobWorkingMemory) -> list[dict[str, str]]:
        system = (
            "Eres el JobStepDecider de Nexo. Decide el siguiente paso tras observar resultados. "
            "Devuelve solo JSON fenced con status CONTINUE, COMPLETE, BLOCKED o NEED_APPROVAL. "
            "No repitas tests fallidos sin un patch aplicado o propuesto entre medias; si ya hay archivos fuente "
            "leidos y el harness fallo, el siguiente paso debe ser reparar con changes completos, no volver a validar. "
            "Si la memoria incluye un harness/run_checks.py, tratalo como especificacion ejecutable: satisface todas "
            "sus aserciones, no solo el primer fallo impreso. "
            "Para patches usa exclusivamente changes con path y content completo del archivo; no uses pseudo-diffs "
            "por linea, ni campos file/changes descriptivos. Conserva clases/funciones publicas existentes y no "
            "entregues archivos truncados."
        )
        failed_tests_guidance = ""
        explicit_command = _explicit_python_command(job)
        if explicit_command and _failed_command_since_last_write(working_memory, explicit_command):
            failed_tests_guidance = (
                "\nRegla de progreso: el comando "
                f"{explicit_command} ya fallo y no hay patch posterior. "
                "No lo repitas todavia; emite propose_patch/apply_patch con cambios completos sobre los modulos fuente."
            )
        context_block = attached_context_block(job, max_chars=2500)
        user = (
            f"Objetivo: {job.objective}\n"
            f"Input: {job.input_query}\n"
            f"Estado: {job.status}\n"
            f"Autonomous: {job.autonomous}\n\n"
            f"Memoria de trabajo:\n{working_memory.summarize(8000)}\n\n"
            f"{failed_tests_guidance}\n\n"
            f"{context_block}"
            "Formato CONTINUE:\n"
            "```json\n"
            '{"status":"CONTINUE","rationale":"...","next_actions":[{"action_type":"search_repo",'
            '"args":{"query":"..."},"expected_output":"..."}]}\n'
            "```\n"
            "Formato patch valido:\n"
            "```json\n"
            '{"status":"CONTINUE","rationale":"reparar","next_actions":[{"action_type":"apply_patch",'
            '"args":{"changes":[{"path":"modulo.py","operation":"replace","language":"python",'
            '"content":"# contenido completo corregido\\n"}]}}]}\n'
            "```\n"
            "Formato COMPLETE/BLOCKED equivalente con completion_summary o blocked_reason."
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _extract_evidence(job: AgentJob, memory: JobWorkingMemory) -> tuple[tuple[str, ...], tuple[str, ...]]:
    evidence: list[str] = []
    missing: list[str] = []

    if memory.observations:
        for obs in memory.observations[-6:]:
            evidence.append(f"{obs.action_type}/{obs.status}: {obs.summary[:120]}")
    else:
        missing.append("no_observations")

    if memory.facts:
        evidence.extend(f"fact: {fact[:80]}" for fact in memory.facts[-4:])
    else:
        missing.append("no_facts")

    if job.affected_paths:
        evidence.append(f"affected_paths: {', '.join(job.affected_paths[:4])}")
    else:
        missing.append("no_affected_paths")

    test_obs = [obs for obs in memory.observations if obs.action_type == "run_tests"]
    if test_obs:
        last = test_obs[-1]
        evidence.append(f"last_tests: {last.status} {last.summary[:80]}")
    else:
        missing.append("no_test_results")

    return tuple(evidence), tuple(missing)


def _progress_signal(status: str, memory: JobWorkingMemory) -> str:
    if status == "COMPLETE":
        return "verification"
    has_tests = any(obs.action_type == "run_tests" for obs in memory.observations)
    if has_tests:
        return "verification"
    if memory.observations:
        last = memory.observations[-1]
        if last.action_type in {"apply_patch", "propose_patch"}:
            return "repair_attempt"
        if last.action_type in {"read_file", "search_repo", "retrieve_context"}:
            return "new_evidence"
    return "no_progress"


def _explicit_python_command(job: AgentJob) -> str:
    text = f"{job.objective}\n{job.input_query}"
    match = _PYTHON_COMMAND_RE.search(text)
    if not match:
        return ""
    command = f"{match.group('exe')} {match.group('script')}{match.group('args') or ''}"
    return command.replace("\\", "/").strip()


def _harden_next_actions_for_job(
    job: AgentJob,
    memory: JobWorkingMemory,
    actions: tuple[AgentAction, ...],
) -> tuple[AgentAction, ...]:
    explicit_command = _explicit_python_command(job)
    if not explicit_command:
        return actions
    expected = explicit_command.replace("\\", "/").strip()
    has_write = any(action.action_type in {"propose_patch", "apply_patch", "repair_patch"} for action in actions)
    rerun_blocked = _failed_command_since_last_write(memory, expected) and not has_write
    hardened: list[AgentAction] = []
    for action in actions:
        action = _rebase_patch_action_for_observed_targets(job, memory, action)
        if action is None:
            continue
        command = str(action.args.get("command", "")).replace("\\", "/").strip()
        if action.action_type == "run_tests" and command != expected:
            continue
        if action.action_type == "run_tests" and rerun_blocked:
            continue
        if action.action_type in {"run_safe_command", "run_read_only_command"} and command == expected:
            continue
        hardened.append(action)
    if not rerun_blocked and not any(
        action.action_type == "run_tests" and str(action.args.get("command", "")).replace("\\", "/").strip() == expected
        for action in hardened
    ):
        hardened.append(AgentAction(action_type="run_tests", args={"command": expected}, risk_class="SANDBOX"))
    return tuple(hardened[:4])


def _failed_command_since_last_write(memory: JobWorkingMemory, _command: str) -> bool:
    for observation in reversed(memory.observations):
        if (
            observation.action_type in {"apply_patch", "repair_patch", "rollback_patch"}
            and observation.status == "PASS"
        ):
            return False
        if observation.action_type != "run_tests":
            continue
        excerpt = observation.output_excerpt.replace("\\", "/")
        if "returncode: 0" in excerpt or 'returncode": 0' in excerpt:
            return False
        if "returncode: " in excerpt or 'returncode": ' in excerpt:
            return True
    return False


def _rebase_patch_action_for_observed_targets(
    job: AgentJob,
    memory: JobWorkingMemory,
    action: AgentAction,
) -> AgentAction | None:
    if action.action_type not in {"propose_patch", "apply_patch", "repair_patch"}:
        return action
    explicit_roots = _explicit_target_roots(job)
    if not explicit_roots:
        return action
    path_map = _observed_target_path_map(memory, explicit_roots)
    if not path_map:
        return action
    args = dict(action.args)
    raw_changes = args.get("changes")
    if not isinstance(raw_changes, list):
        return action
    rebased: list[object] = []
    changed = False
    for item in raw_changes:
        if not isinstance(item, dict):
            rebased.append(item)
            continue
        updated = dict(item)
        for field in ("path", "new_path"):
            raw_path = str(updated.get(field, "") or "").replace("\\", "/").strip()
            if not raw_path:
                continue
            normalized = _normalize_patch_path(raw_path)
            if any(normalized == root or normalized.startswith(root.rstrip("/") + "/") for root in explicit_roots):
                continue
            target = path_map.get(normalized)
            if target is None:
                target = next(
                    (
                        observed
                        for suffix, observed in path_map.items()
                        if suffix.endswith("/" + normalized) or observed.endswith("/" + normalized)
                    ),
                    "",
                )
            if not target:
                return None
            updated[field] = target
            changed = True
        rebased.append(updated)
    if not changed:
        return action
    args["changes"] = rebased
    return AgentAction(
        action_type=action.action_type,
        args=args,
        risk_class=action.risk_class,
        confirmation_policy=action.confirmation_policy,
        confirmation_token=action.confirmation_token,
        requires_confirmation=action.requires_confirmation,
        expected_output=action.expected_output,
        status=action.status,
        result=action.result,
        action_id=action.action_id,
        created_at=action.created_at,
    )


def _explicit_target_roots(job: AgentJob) -> tuple[str, ...]:
    text = f"{job.objective}\n{job.input_query}"
    roots: list[str] = []
    for match in re.finditer(r"(?P<path>[A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*[/\\])", text):
        normalized = _normalize_patch_path(match.group("path")).rstrip("/")
        if normalized and normalized not in roots:
            roots.append(normalized)
    return tuple(roots)


def _observed_target_path_map(memory: JobWorkingMemory, roots: tuple[str, ...]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for observation in memory.observations:
        if observation.action_type not in {"read_file", "read_many_files", "search_repo"}:
            continue
        for raw_path in observation.paths:
            normalized = _normalize_patch_path(raw_path)
            observed = _relative_to_explicit_root(normalized, roots)
            if not observed:
                continue
            parts = observed.split("/")
            for index in range(len(parts)):
                suffix = "/".join(parts[index:])
                if suffix:
                    mapping.setdefault(suffix, observed)
            mapping.setdefault(observed, observed)
    return mapping


def _relative_to_explicit_root(path: str, roots: tuple[str, ...]) -> str:
    for root in roots:
        marker = root.rstrip("/")
        if path == marker or path.startswith(marker + "/"):
            return path
        needle = "/" + marker + "/"
        index = path.find(needle)
        if index != -1:
            return path[index + 1 :]
    return ""


def _normalize_patch_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.strip("/")
