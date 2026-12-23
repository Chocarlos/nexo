from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from nexo.action_contracts import RUNTIME_ACTION_TYPES, normalize_action_kind
from nexo.agent_action_commands import (
    approval_grant_allows,
    execute_run_read_only_command,
    execute_run_safe_command,
    execute_run_tests,
    resolve_test_pending,
)
from nexo.agent_action_diagnostics import (
    execute_diagnose_test_failure,
    execute_run_lsp_check,
    lsp_target_paths,
)
from nexo.agent_action_filesystem import (
    CENTRAL_PERMISSION_ACTIONS,
    REGISTRY_RUNTIME_ACTIONS,
    execute_registry_action,
    server_risk_for_action,
)
from nexo.agent_action_patching import (
    execute_apply_patch,
    execute_classify_patch_risk,
    execute_preview_patch,
    execute_propose_patch,
    execute_repair_patch,
    execute_rollback_patch,
    execute_verify_patch,
    has_workspace_write_access,
    rollback_failed_apply,
)
from nexo.agent_action_reading import (
    execute_inspect_inventory,
    execute_list_dir,
    execute_read_file,
    execute_read_many_files,
    execute_refresh_inventory,
    execute_search_repo,
)
from nexo.agent_action_reporting import (
    execute_ask_user,
    execute_close_job,
    execute_close_mission,
    execute_emit_report,
    execute_final_report,
    execute_request_approval,
)
from nexo.approval_grants import (
    reject_reserved_approval_fields,
    scrub_reserved_approval_fields,
)
from nexo.input_validation import optional_bool
from nexo.inventory import ProjectInventory
from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager, clamp_read_chars
from nexo.redaction import redact_sensitive_text
from nexo.retrieval import RetrievalEngine
from nexo.risk_policy import RiskClass
from nexo.shell_runner import PendingAction, SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger

if TYPE_CHECKING:
    from nexo.command_execution import RunCommandService
    from nexo.embeddings import LocalEmbeddingStore
    from nexo.filesystem_scope import FilesystemScopeResolver
    from nexo.lsp.manager import LspManager
    from nexo.tools import AgentToolRegistry
    from nexo.workspace_locks import WorkspaceLockManager

ACTION_TYPES = RUNTIME_ACTION_TYPES

ACTION_STATUSES = {"pending", "running", "awaiting_approval", "blocked", "failed", "completed"}
JSON_FENCE_RE = re.compile(r"```(?:json|actions)?\s*(?P<body>.*?)\s*```", re.DOTALL | re.IGNORECASE)
JsonDict = dict[str, Any]
MAX_READ_MANY_FILES = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validated_risk_class(value: object) -> str:
    raw = str(value or RiskClass.READ_ONLY.value)
    try:
        return RiskClass(raw).value
    except ValueError as exc:
        raise ValueError(f"risk_class invalido: {raw}") from exc


def _migrate_legacy_risk(value: object, *, action_type: str) -> tuple[str, str]:
    raw = str(value or RiskClass.READ_ONLY.value).strip().upper()
    if raw == "CONFIRM":
        return _default_risk_for_action(action_type), "confirm"
    if raw == "CONFIRM_STRICT":
        return _default_risk_for_action(action_type), "confirm_strict"
    return raw, ""


def _default_risk_for_action(action_type: str) -> str:
    normalized = str(action_type or "")
    if normalized in {"run_tests", "verify_patch", "diagnose_test_failure", "run_lsp_check"}:
        return RiskClass.SANDBOX.value
    if normalized in {"run_safe_command", "run_read_only_command"}:
        return RiskClass.SHELL_SAFE.value
    if normalized in {"apply_patch", "propose_patch", "repair_patch", "rollback_patch"}:
        return RiskClass.FILE_WRITE.value
    return RiskClass.READ_ONLY.value


@dataclass(frozen=True)
class AgentAction:
    action_type: str
    args: JsonDict = field(default_factory=dict)
    risk_class: str = "READ_ONLY"
    confirmation_policy: str = ""
    confirmation_token: str = ""
    requires_confirmation: bool = False
    expected_output: str = ""
    status: str = "pending"
    result: JsonDict | None = None
    action_id: str = field(default_factory=lambda: f"act_{uuid4().hex[:12]}")
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if self.action_type not in ACTION_TYPES:
            raise ValueError(f"Accion de agente desconocida: {self.action_type}")
        if self.status not in ACTION_STATUSES:
            raise ValueError(f"Estado de accion invalido: {self.status}")
        server_risk = server_risk_for_action(self.action_type)
        if server_risk is not None:
            object.__setattr__(self, "risk_class", server_risk)

    def with_status(self, status: str, *, result: JsonDict | None = None) -> AgentAction:
        if status not in ACTION_STATUSES:
            raise ValueError(f"Estado de accion invalido: {status}")
        return replace(self, status=status, result=result if result is not None else self.result)

    def to_dict(self) -> JsonDict:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "args": self.args,
            "risk_class": self.risk_class,
            "confirmation_policy": self.confirmation_policy,
            "confirmation_token": self.confirmation_token,
            "requires_confirmation": self.requires_confirmation,
            "expected_output": self.expected_output,
            "status": self.status,
            "result": self.result,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> AgentAction:
        args = payload.get("args", {})
        if not isinstance(args, dict):
            raise ValueError("args debe ser un objeto")
        action_type = normalize_action_kind(payload.get("action_type", ""))
        risk_class, migrated_policy = _migrate_legacy_risk(
            payload.get("risk_class", _default_risk_for_action(action_type)),
            action_type=action_type,
        )
        confirmation_policy = str(payload.get("confirmation_policy", "") or migrated_policy)
        scrubbed_args = scrub_reserved_approval_fields(args)
        safe_args = {str(key): item for key, item in scrubbed_args.items()} if isinstance(scrubbed_args, dict) else {}
        return cls(
            action_id=str(payload.get("action_id", "")) or f"act_{uuid4().hex[:12]}",
            action_type=action_type,
            args=safe_args,
            risk_class=_validated_risk_class(risk_class),
            confirmation_policy=confirmation_policy,
            confirmation_token="" if not confirmation_policy else str(payload.get("confirmation_token", "")),
            requires_confirmation=optional_bool(payload, "requires_confirmation", default=False),
            expected_output=str(payload.get("expected_output", "")),
            status=str(payload.get("status", "pending") or "pending"),
            result=payload.get("result") if isinstance(payload.get("result"), dict) else None,
            created_at=str(payload.get("created_at", "")) or _now(),
        )


@dataclass(frozen=True)
class ActionExecutionResult:
    action: AgentAction
    message: str
    requires_approval: bool = False
    pending_action: PendingAction | None = None
    pending_patch: PendingPatch | None = None
    blocked_reason: str = ""

    @property
    def completed(self) -> bool:
        return self.action.status == "completed"


class AgentActionParser:
    def parse(self, text: str) -> tuple[AgentAction, ...]:
        payload = load_json_payload(text)
        raw_actions: Any
        if isinstance(payload, dict) and "actions" in payload:
            raw_actions = payload["actions"]
        else:
            raw_actions = payload
        if isinstance(raw_actions, dict):
            raw_actions = [raw_actions]
        if not isinstance(raw_actions, list):
            raise ValueError("La salida de acciones debe ser un objeto o lista JSON.")
        return tuple(self._parse_one(item) for item in raw_actions)

    @staticmethod
    def _parse_one(payload: object) -> AgentAction:
        if not isinstance(payload, dict):
            raise ValueError("Cada accion debe ser un objeto JSON.")
        if "action_type" not in payload:
            raise ValueError("Cada accion requiere action_type.")
        normalized_payload = dict(payload)
        reject_reserved_approval_fields(normalized_payload, context="accion generada por modelo")
        normalized_payload["action_type"] = normalize_action_kind(payload.get("action_type"))
        args = normalized_payload.get("args")
        if (
            normalized_payload["action_type"] == "read_file"
            and isinstance(args, dict)
            and "paths" in args
            and "path" not in args
        ):
            normalized_payload["action_type"] = "read_many_files"
        return AgentAction.from_dict(normalized_payload)


def load_json_payload(text: str) -> object:
    match = JSON_FENCE_RE.search(text.strip())
    raw = match.group("body") if match else text.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("No se pudo parsear JSON de acciones.") from exc


class ActionExecutor:
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory | None = None,
        shell_runner: SafeShellRunner | None = None,
        patcher: RepoPatcher | None = None,
        verifier: PostPatchVerifier | None = None,
        tool_evidence_ledger: ToolEvidenceLedger | None = None,
        embedding_store: LocalEmbeddingStore | None = None,
        workspace_locks: WorkspaceLockManager | None = None,
        lsp_manager: LspManager | None = None,
        permission_scope_resolver: FilesystemScopeResolver | None = None,
        run_command_service: RunCommandService | None = None,
        tool_registry: AgentToolRegistry | None = None,
        max_read_chars: int = 6000,
        max_output_chars: int = 4000,
    ) -> None:
        self.project_context = project_context
        self.inventory = inventory
        self.shell_runner = shell_runner
        self.patcher = patcher
        self.verifier = verifier
        self.tool_evidence_ledger = tool_evidence_ledger
        self.workspace_locks = workspace_locks
        self.permission_scope_resolver = permission_scope_resolver
        self.run_command_service = run_command_service
        self.tool_registry = tool_registry
        # Capa LSP one-shot (Pyright) para diagnosticos estructurados antes/durante el
        # parcheo. Opcional: si falta, run_lsp_check hace skip honesto sin romper.
        self.lsp_manager = lsp_manager
        # Sin embedding_store, el retrieval del agente autónomo caía a ranking
        # léxico degradado (M1). Se inyecta para usar ranking semántico real.
        self.embedding_store = embedding_store
        self.max_read_chars = max_read_chars
        self.max_output_chars = max_output_chars

    def execute(
        self,
        action: AgentAction,
        *,
        job_id: str = "",
        mission_id: str = "",
        source: str = "agent_runtime",
        workspace_lock_result: object | None = None,
        workspace_lock_required: bool = False,
        approval_grant: object | None = None,
    ) -> ActionExecutionResult:
        from nexo.execution_capabilities import DENIAL_MESSAGE, effect_denial

        denied = effect_denial(action.action_type)
        if denied:
            blocked = action.with_status("blocked", result={"error": denied})
            return self._record_evidence(
                ActionExecutionResult(blocked, DENIAL_MESSAGE, blocked_reason=denied),
                original_action=action,
                job_id=job_id,
                mission_id=mission_id,
                source=source,
            )
        use_registry_handler = action.action_type in REGISTRY_RUNTIME_ACTIONS and self.tool_registry is not None
        handler: Any = None if use_registry_handler else getattr(self, f"_execute_{action.action_type}", None)
        if use_registry_handler:
            handler = execute_registry_action
        if handler is None:
            blocked = action.with_status("blocked", result={"error": "unknown_action"})
            return self._record_evidence(
                ActionExecutionResult(blocked, "Accion desconocida.", blocked_reason="unknown_action"),
                original_action=action,
                job_id=job_id,
                mission_id=mission_id,
                source=source,
            )
        try:
            if action.action_type == "apply_patch":
                result = handler(
                    action,
                    job_id=job_id,
                    workspace_lock_result=workspace_lock_result,
                    workspace_lock_required=workspace_lock_required,
                    approval_grant=approval_grant,
                )
            elif action.action_type in {"run_safe_command", "run_read_only_command", "run_tests"}:
                result = handler(action, job_id=job_id, approval_grant=approval_grant)
            elif action.action_type in {"emit_report", "final_report", "close_job", "close_mission"}:
                result = handler(action, job_id=job_id, mission_id=mission_id)
            elif use_registry_handler:
                result = handler(
                    self,
                    action,
                    job_id=job_id,
                    mission_id=mission_id,
                    approval_grant=approval_grant,
                    workspace_lock_result=workspace_lock_result,
                    workspace_lock_required=workspace_lock_required,
                )
            else:
                result = handler(action)
        except Exception as exc:
            safe_error = redact_sensitive_text(str(exc), 600)
            failed = action.with_status("failed", result={"error": safe_error})
            result = ActionExecutionResult(failed, f"Accion fallida: {safe_error}", blocked_reason=safe_error)
        return self._record_evidence(
            result,
            original_action=action,
            job_id=job_id,
            mission_id=mission_id,
            source=source,
        )

    def controls_confirmation_for_action(self, action: AgentAction) -> bool:
        """True cuando un handler confiable deriva el gate, preview y token reales."""

        if action.action_type in REGISTRY_RUNTIME_ACTIONS:
            return self.tool_registry is not None
        return action.action_type in CENTRAL_PERMISSION_ACTIONS

    def clone_for_workspace(self, workspace_path: Path) -> ActionExecutor:
        from nexo.action_executor_workspace import clone_action_executor

        return clone_action_executor(self, workspace_path)

    def _record_evidence(
        self,
        result: ActionExecutionResult,
        *,
        original_action: AgentAction,
        job_id: str,
        mission_id: str,
        source: str,
    ) -> ActionExecutionResult:
        if self.tool_evidence_ledger is None:
            return result
        action_result = result.action.result or {}
        if action_result.get("tool_evidence_id"):
            return result
        artifacts = dict(action_result)
        safe_input = scrub_reserved_approval_fields(original_action.args)
        output_parts = []
        for key in ("content", "context", "stdout", "stderr", "preview", "report", "final_result"):
            if key in artifacts and artifacts.get(key):
                output_parts.append(str(artifacts.get(key)))
        # P0-2: para herramientas de test el "ok" operativo depende del OUTCOME
        # (no de que la accion quedara 'completed'). Pasamos outcome explicito;
        # el ledger ademas lo deriva del returncode como defensa en profundidad.
        action_outcome = str(action_result.get("outcome", "")).strip().lower()
        ledger_ok = result.action.status == "completed"
        if "returncode" in artifacts and artifacts.get("returncode") is not None:
            try:
                returncode = int(str(artifacts.get("returncode")).strip())
            except (TypeError, ValueError):
                ledger_ok = False
                action_outcome = "unknown"
            else:
                if returncode != 0:
                    ledger_ok = False
                    action_outcome = "fail"
                elif not action_outcome and result.action.status == "completed":
                    action_outcome = "pass"
        if action_outcome:
            ledger_ok = result.action.status == "completed" and action_outcome == "pass"
        record = self.tool_evidence_ledger.record_tool_result(
            tool_name=original_action.action_type,
            action_type=original_action.action_type,
            input_payload=safe_input if isinstance(safe_input, dict) else {},
            status=result.action.status,
            ok=ledger_ok,
            output="\n".join(output_parts) or result.message,
            error=artifacts.get("error", "") or result.blocked_reason,
            artifacts=artifacts,
            workspace=self.project_context.profile.root_path,
            source=source,
            job_id=job_id,
            mission_id=mission_id,
            outcome=action_outcome,
            action_id=original_action.action_id,
        )
        updated_result = dict(result.action.result or {})
        updated_result.setdefault("tool_evidence_id", record.evidence_id)
        return replace(result, action=result.action.with_status(result.action.status, result=updated_result))

    def _execute_read_file(self, action: AgentAction) -> ActionExecutionResult:
        return execute_read_file(self, action)

    def _execute_read_many_files(self, action: AgentAction) -> ActionExecutionResult:
        return execute_read_many_files(self, action, max_paths=MAX_READ_MANY_FILES)

    def _execute_list_dir(self, action: AgentAction) -> ActionExecutionResult:
        return execute_list_dir(self, action)

    def _execute_search_repo(self, action: AgentAction) -> ActionExecutionResult:
        return execute_search_repo(self, action, retrieval_engine_cls=RetrievalEngine)

    def _execute_retrieve_context(self, action: AgentAction) -> ActionExecutionResult:
        return self._execute_search_repo(action)

    def _execute_inspect_inventory(self, action: AgentAction) -> ActionExecutionResult:
        return execute_inspect_inventory(self, action)

    def _execute_inspect_project(self, action: AgentAction) -> ActionExecutionResult:
        return self._execute_inspect_inventory(action)

    def _execute_refresh_inventory(self, action: AgentAction) -> ActionExecutionResult:
        return execute_refresh_inventory(self, action)

    def _execute_run_safe_command(
        self,
        action: AgentAction,
        *,
        job_id: str = "",
        approval_grant: object | None = None,
    ) -> ActionExecutionResult:
        return execute_run_safe_command(self, action, job_id=job_id, approval_grant=approval_grant)

    def _execute_run_read_only_command(
        self,
        action: AgentAction,
        *,
        job_id: str = "",
        approval_grant: object | None = None,
    ) -> ActionExecutionResult:
        return execute_run_read_only_command(self, action, job_id=job_id, approval_grant=approval_grant)

    @staticmethod
    def _approval_grant_allows(
        approval_grant: object | None,
        *,
        job_id: str,
        action: AgentAction,
        risk_class: str,
        confirmation_policy: str,
        confirmation_token: str = "",
    ) -> tuple[bool, str]:
        return approval_grant_allows(
            approval_grant,
            job_id=job_id,
            action=action,
            risk_class=risk_class,
            confirmation_policy=confirmation_policy,
            confirmation_token=confirmation_token,
        )

    def _execute_propose_patch(self, action: AgentAction) -> ActionExecutionResult:
        return execute_propose_patch(self, action)

    def _execute_apply_patch(
        self,
        action: AgentAction,
        *,
        job_id: str = "",
        workspace_lock_result: object | None = None,
        workspace_lock_required: bool = False,
        approval_grant: object | None = None,
    ) -> ActionExecutionResult:
        return execute_apply_patch(
            self,
            action,
            job_id=job_id,
            workspace_lock_result=workspace_lock_result,
            workspace_lock_required=workspace_lock_required,
            approval_grant=approval_grant,
        )

    def _rollback_failed_apply(
        self,
        snapshot: object | None,
        *,
        report: str,
        expected_hashes: dict[str, str] | None = None,
        owner_job_id: str = "",
    ) -> bool:
        return rollback_failed_apply(
            self,
            snapshot,
            report=report,
            expected_hashes=expected_hashes,
            owner_job_id=owner_job_id,
        )

    def _has_workspace_write_access(
        self,
        *,
        job_id: str,
        pending_patch: PendingPatch,
        workspace_lock_result: object | None,
    ) -> bool:
        return has_workspace_write_access(
            self,
            job_id=job_id,
            pending_patch=pending_patch,
            workspace_lock_result=workspace_lock_result,
        )

    def _resolve_test_pending(self, explicit_command: str) -> PendingAction | None:
        return resolve_test_pending(self, explicit_command)

    def _execute_run_tests(
        self,
        action: AgentAction,
        *,
        job_id: str = "",
        approval_grant: object | None = None,
    ) -> ActionExecutionResult:
        return execute_run_tests(self, action, job_id=job_id, approval_grant=approval_grant)

    def _execute_diagnose_test_failure(self, action: AgentAction) -> ActionExecutionResult:
        return execute_diagnose_test_failure(self, action)

    def _lsp_target_paths(self, action: AgentAction) -> list[str]:
        return lsp_target_paths(action)

    def _execute_run_lsp_check(self, action: AgentAction) -> ActionExecutionResult:
        return execute_run_lsp_check(self, action)

    def _execute_expand_dependencies(self, action: AgentAction) -> ActionExecutionResult:
        if self.inventory is None:
            raise ValueError("Inventario no disponible.")
        path = str(action.args.get("path", "")).replace("\\", "/")
        entry = self.inventory.refresh().by_path().get(path)
        dependencies = list(getattr(entry, "dependencies", []) or []) if entry else []
        completed = action.with_status(
            "completed",
            result={"path": path, "dependencies": dependencies},
        )
        return ActionExecutionResult(completed, "Dependencias expandidas.")

    def _execute_read_related_tests(self, action: AgentAction) -> ActionExecutionResult:
        if self.inventory is None:
            raise ValueError("Inventario no disponible.")
        path = str(action.args.get("path", ""))
        tests = [str(item) for item in self.inventory.refresh().tests]
        if path:
            stem = Path(path).stem.lower().replace("test_", "")
            tests = [item for item in tests if stem and stem in Path(item).stem.lower()] or tests[:4]
        completed = action.with_status("completed", result={"paths": tests})
        return ActionExecutionResult(completed, "Tests relacionados identificados.")

    def _execute_capture_observation(self, action: AgentAction) -> ActionExecutionResult:
        awaiting = action.with_status("awaiting_approval", result={"reason": "local_observation_requires_approval"})
        return ActionExecutionResult(
            awaiting,
            "La observacion local requiere aprobacion explicita.",
            requires_approval=True,
        )

    def _execute_verify_patch(self, action: AgentAction) -> ActionExecutionResult:
        return execute_verify_patch(self, action)

    def _execute_preview_patch(self, action: AgentAction) -> ActionExecutionResult:
        return execute_preview_patch(self, action)

    def _execute_classify_patch_risk(self, action: AgentAction) -> ActionExecutionResult:
        return execute_classify_patch_risk(self, action)

    def _execute_rollback_patch(self, action: AgentAction) -> ActionExecutionResult:
        return execute_rollback_patch(self, action)

    def _execute_repair_patch(self, action: AgentAction) -> ActionExecutionResult:
        return execute_repair_patch(self, action)

    def _execute_request_approval(self, action: AgentAction) -> ActionExecutionResult:
        return execute_request_approval(self, action)

    def _execute_ask_user(self, action: AgentAction) -> ActionExecutionResult:
        return execute_ask_user(self, action)

    def _execute_emit_report(
        self, action: AgentAction, *, job_id: str = "", mission_id: str = ""
    ) -> ActionExecutionResult:
        return execute_emit_report(self, action, job_id=job_id, mission_id=mission_id)

    def _execute_final_report(
        self, action: AgentAction, *, job_id: str = "", mission_id: str = ""
    ) -> ActionExecutionResult:
        return execute_final_report(self, action, job_id=job_id, mission_id=mission_id)

    def _clamp_read_chars(self, value: object, *, default: int) -> int:
        return clamp_read_chars(value, default=default, maximum=self.max_read_chars)

    def _execute_close_job(
        self, action: AgentAction, *, job_id: str = "", mission_id: str = ""
    ) -> ActionExecutionResult:
        return execute_close_job(self, action, job_id=job_id, mission_id=mission_id)

    def _execute_close_mission(
        self, action: AgentAction, *, job_id: str = "", mission_id: str = ""
    ) -> ActionExecutionResult:
        return execute_close_mission(self, action, job_id=job_id, mission_id=mission_id)

    def _patch_from_action(self, action: AgentAction) -> PendingPatch:
        raw_patch = action.args.get("pending_patch")
        if isinstance(raw_patch, dict):
            parsed = PendingPatch.from_dict(raw_patch)
            if parsed:
                return parsed
        response_text = str(action.args.get("response_text", ""))
        if response_text.strip():
            extracted = self.patcher.extract(response_text) if self.patcher else None
            if extracted:
                return extracted
        raw_changes = action.args.get("changes", [])
        if not raw_changes:
            raw_changes = _compatible_patch_changes(action.args)
        if not isinstance(raw_changes, list):
            raise ValueError("propose/apply_patch requiere changes o response_text.")
        changes: list[ProposedFileChange] = []
        for item in raw_changes:
            if not isinstance(item, dict):
                raise ValueError("cada cambio de patch debe ser un objeto")
            changes.append(ProposedFileChange.from_dict(_normalize_patch_change_item(item)))
        if not changes:
            raise ValueError("No hay cambios validos para el patch.")
        pending_patch = PendingPatch(
            changes=tuple(changes),
            source_excerpt=json.dumps(raw_changes, ensure_ascii=False)[:1200],
            origin_request=str(action.args.get("origin_request", "")),
        )
        _validate_python_patch_contracts(self.project_context, pending_patch)
        return pending_patch


def _compatible_patch_changes(args: JsonDict) -> list[dict[str, object]]:
    raw_modifications = args.get("modifications")
    if raw_modifications is None:
        return []
    files = _files_to_modify(args.get("files_to_modify") or args.get("files"))
    if isinstance(raw_modifications, dict):
        if all(isinstance(value, dict) for value in raw_modifications.values()):
            raw_items = [
                {"path": str(path), **dict(value)}
                for path, value in raw_modifications.items()
                if isinstance(value, dict)
            ]
        else:
            raw_items = [raw_modifications]
    elif isinstance(raw_modifications, list):
        raw_items = raw_modifications
    else:
        raise ValueError("modifications debe ser un objeto o lista de objetos con contenido completo.")
    changes: list[dict[str, object]] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError("cada item de modifications debe ser un objeto")
        path = item.get("path") or item.get("file") or item.get("file_path")
        if not path and index < len(files):
            path = files[index]
        content = (
            item.get("content")
            if "content" in item
            else item.get("new_content")
            if "new_content" in item
            else item.get("replacement")
            if "replacement" in item
            else item.get("replace_with")
            if "replace_with" in item
            else item.get("updated_content")
        )
        if not str(path or "").strip() or content is None:
            raise ValueError(
                "modifications requiere path/file y content/new_content/replacement con el contenido completo."
            )
        changes.append(
            {
                "path": str(path),
                "content": str(content),
                "language": str(item.get("language", "text")),
                "operation": str(item.get("operation", item.get("mode", "replace"))),
                "new_path": str(item.get("new_path", "")),
                "reason": str(item.get("reason", "")),
            }
        )
    return changes


def _files_to_modify(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return []


def _normalize_patch_change_item(item: dict[str, object]) -> dict[str, object]:
    normalized = dict(item)
    if "path" not in normalized and "file" in normalized:
        normalized["path"] = normalized["file"]
    operation = str(normalized.get("operation", normalized.get("mode", "replace")) or "replace").strip().lower()
    has_content = any(
        key in normalized for key in ("content", "new_content", "replacement", "replace_with", "updated_content")
    )
    if "content" not in normalized:
        for key in ("new_content", "replacement", "replace_with", "updated_content"):
            if key in normalized:
                normalized["content"] = normalized[key]
                break
    if operation != "delete" and not has_content:
        raise ValueError("cada cambio de patch requiere path y content completo; no se aceptan pseudo-diffs.")
    return normalized


def _validate_python_patch_contracts(project_context: ProjectContextManager, pending_patch: PendingPatch) -> None:
    for change in pending_patch.changes:
        if change.operation not in {PatchOperation.CREATE, PatchOperation.REPLACE}:
            continue
        if not change.path.replace("\\", "/").endswith(".py"):
            continue
        try:
            target = project_context.resolve_path(change.path)
        except ValueError:
            continue
        if not isinstance(target, Path):
            continue
        try:
            new_tree = ast.parse(change.content)
        except SyntaxError as exc:
            raise ValueError(f"El contenido propuesto para {change.path} no parsea en Python: {exc.msg}.") from exc
        if change.operation != PatchOperation.REPLACE:
            continue
        if not target.exists() or not target.is_file():
            continue
        try:
            old_tree = ast.parse(target.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        old_symbols = _public_top_level_symbols(old_tree)
        if not old_symbols:
            continue
        new_symbols = _public_top_level_symbols(new_tree)
        missing = sorted(set(old_symbols) - set(new_symbols))
        if missing:
            raise ValueError(
                f"El patch de {change.path} elimina simbolos publicos existentes: {', '.join(missing[:5])}."
            )
        for name, old_node in old_symbols.items():
            new_node = new_symbols.get(name)
            if isinstance(old_node, (ast.FunctionDef, ast.AsyncFunctionDef)) and isinstance(
                new_node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                if _function_has_return(old_node) and not _function_has_return(new_node):
                    raise ValueError(f"El patch de {change.path} elimina return en la funcion publica {name}.")


def _public_top_level_symbols(tree: ast.AST) -> dict[str, ast.AST]:
    symbols: dict[str, ast.AST] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            symbols[node.name] = node
    return symbols


def _function_has_return(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(child, ast.Return) for child in ast.walk(node))
