"""Staging aislado, reconciliacion de propuestas e integracion por riesgo (T3.4 / P4).

Modulo auxiliar de ``nexo.subagent_orchestration``:
- Ejecucion aislada de implementadores en staging fisico temporal
  (``run_implementer_in_staging``) sin mutar el workspace principal.
- Contrato completo ``StagedSubAgentProposal`` con digest SHA-256 y ``base_file_hashes``.
- Reconciliacion de conflictos y hashes obsoletos (``reconcile_staged_proposals``).
- Evaluacion de 4 niveles de riesgo (bajo, moderado, alto, prohibido) consumiendo P1
  y ``RepoPatcher`` (Contrato C2) e integracion controlada (``integrate_staged_proposal``).
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexo.subagent_runtime import SubagentUsageObserver

import nexo.permission_policy as _perm_mod
from nexo.approval_tokens import matches_strict_token
from nexo.cancellation import OperationCancelled, cancellation_scope, raise_if_cancelled
from nexo.contracts import JsonDict
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import PermissionMode
from nexo.event_bus import AgentEvent
from nexo.execution_capabilities import READONLY_MODES, current_capabilities
from nexo.filesystem_scope import MutationPathChangedError, normalize_project_relative_parts, open_guarded_parent
from nexo.patch_record import hash_paths
from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher, WorkspaceLockConflict
from nexo.permission_policy import PermissionAction, PermissionModePolicy
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy, RiskClass, RiskDecision
from nexo.subagent_evidence import build_delegation_audit_record
from nexo.subagents import SubAgentResult, SubAgentTask, _patch_paths
from nexo.tool_registry_views import (
    ACTIVE_SUBAGENT_DEPTH,
    FORBIDDEN_EXPLORER_PREFIXES,
    FORBIDDEN_SUBAGENT_TOOLS,
    IMPLEMENTER_STAGING_ALLOWED_TOOLS,
    ScopedToolRegistryView,
    is_secret_or_sensitive_target,
)

_IGNORED_STAGING_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        ".nexo_data",
        ".chatbot_data",
        ".nexo_staging_data",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".test_tmp",
        "dist",
        "build",
    }
)
_RISK_PROFILE_RANK: dict[str, int] = {
    "read_only": 0,
    "plan_safe": 1,
    "safe_auto": 2,
    "strict": 2,
    "untrusted_repo": 2,
    "ci_agent": 3,
    "developer": 4,
    "trusted_local": 5,
    "full_auto_dev": 6,
}


def _normalize_rel(raw_path: object) -> str:
    return str(raw_path or "").replace("\\", "/").strip()


def _path_escapes_workspace(raw_path: object, scope: tuple[str, ...] = ()) -> bool:
    norm = _normalize_rel(raw_path)
    try:
        parts = normalize_project_relative_parts(norm)
    except ValueError:
        return True
    if any(":" in part or part.lower() in _IGNORED_STAGING_DIRS for part in parts):
        return True
    if scope:
        return not any(norm == s.rstrip("/") or norm.startswith(s.rstrip("/") + "/") for s in scope)
    return False


def _is_hook_governance_target(rel_path: str) -> bool:
    fn = getattr(_perm_mod, "is_hook_governance_path", None)
    if callable(fn) and fn(rel_path):
        return True
    norm = _normalize_rel(rel_path).lower()
    return norm.startswith(".nexo/hooks") or norm.endswith("hooks.json") or "/hooks/" in f"/{norm}"


def _is_critical_mutation_target(rel_path: str) -> bool:
    fn = getattr(_perm_mod, "is_critical_mutation_path", None)
    if callable(fn) and fn(rel_path):
        return True
    norm = _normalize_rel(rel_path).lower()
    if norm.startswith((".github/workflows/", ".git/hooks/", ".git/info/", ".git/")) or norm == ".git/config":
        return True
    return ProjectRiskPolicy.is_sensitive_path(norm)


def _blocked_subagent(
    task: SubAgentTask,
    *,
    reason: str,
    summary: str,
    status: str = "blocked",
    tools_used: tuple[str, ...] = (),
    duration_ms: int = 0,
) -> SubAgentResult:
    return SubAgentResult(
        task_id=task.task_id,
        role=task.role,
        status=status,
        summary=redact_sensitive_text(summary, 400),
        tools_used=tools_used,
        duration_ms=duration_ms,
        blocked_reason=reason,
    )


@dataclass(frozen=True)
class StagedSubAgentProposal:
    subagent_id: str
    objective: str
    affected_files: tuple[str, ...]
    proposed_patch: JsonDict
    base_file_hashes: dict[str, str]
    technical_justification: str
    dependencies: tuple[str, ...] = ()
    tests_executed: tuple[JsonDict, ...] = ()
    identified_risks_and_conflicts: tuple[str, ...] = ()

    @property
    def proposal_digest(self) -> str:
        canonical = json.dumps(
            {
                "affected_files": list(self.affected_files),
                "proposed_patch": self.proposed_patch,
                "base_file_hashes": self.base_file_hashes,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> JsonDict:
        return {
            "subagent_id": self.subagent_id,
            "objective": redact_sensitive_text(self.objective, 600),
            "affected_files": list(self.affected_files),
            "proposed_patch": dict(self.proposed_patch),
            "base_file_hashes": dict(self.base_file_hashes),
            "technical_justification": redact_sensitive_text(self.technical_justification, 800),
            "dependencies": [redact_sensitive_text(str(d), 200) for d in self.dependencies],
            "tests_executed": [dict(t) for t in self.tests_executed],
            "identified_risks_and_conflicts": [
                redact_sensitive_text(str(r), 400) for r in self.identified_risks_and_conflicts
            ],
            "proposal_digest": self.proposal_digest,
        }

    @classmethod
    def from_dict(cls, payload: JsonDict) -> StagedSubAgentProposal:
        if not isinstance(payload, dict):
            raise ValueError("staged_proposal debe ser un objeto")
        raw_affected = tuple(_normalize_rel(p) for p in (payload.get("affected_files") or ()) if _normalize_rel(p))
        raw_patch = payload.get("proposed_patch")
        if not isinstance(raw_patch, dict):
            raise ValueError("proposed_patch requerido en StagedSubAgentProposal")
        raw_hashes = payload.get("base_file_hashes")
        return cls(
            subagent_id=str(payload.get("subagent_id", "")),
            objective=redact_sensitive_text(str(payload.get("objective", "")), 600),
            affected_files=raw_affected,
            proposed_patch=dict(raw_patch),
            base_file_hashes={_normalize_rel(k): str(v) for k, v in raw_hashes.items() if _normalize_rel(k)}
            if isinstance(raw_hashes, dict)
            else {},
            technical_justification=redact_sensitive_text(str(payload.get("technical_justification", "")), 800),
            dependencies=tuple(str(d) for d in (payload.get("dependencies") or ())),
            tests_executed=tuple(dict(t) for t in (payload.get("tests_executed") or ()) if isinstance(t, dict)),
            identified_risks_and_conflicts=tuple(str(r) for r in (payload.get("identified_risks_and_conflicts") or ())),
        )


def _raise_walk_error(error: OSError) -> None:
    raise error


def _copy_workspace_to_staging(
    project_root: Path, staging_root: Path, scope: tuple[str, ...]
) -> tuple[dict[str, str], set[str]]:
    """Copy authorized bytes and retain their digests and excluded paths."""
    staging_root.mkdir(parents=True)
    if not project_root.is_dir():
        raise FileNotFoundError(project_root)
    hashes: dict[str, str] = {}
    excluded: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(project_root, followlinks=False, onerror=_raise_walk_error):
        raise_if_cancelled()
        current_dir = Path(dirpath)
        for dirname in tuple(dirnames):
            child = current_dir / dirname
            relative = child.relative_to(project_root).as_posix()
            if (
                (
                    scope
                    and _path_escapes_workspace(relative, scope)
                    and not any(item.startswith(relative + "/") for item in scope)
                )
                or dirname.lower() in _IGNORED_STAGING_DIRS
                or is_link_or_reparse_point(child)
                or (child / ".git").exists()
                or is_secret_or_sensitive_target(relative, project_root=project_root)
            ):
                excluded.add(relative)
                dirnames.remove(dirname)
        for filename in filenames:
            src = current_dir / filename
            rel = src.relative_to(project_root).as_posix()
            if _path_escapes_workspace(rel, scope) or is_link_or_reparse_point(src) or not src.is_file():
                excluded.add(rel)
                continue
            if is_secret_or_sensitive_target(rel, project_root=project_root):
                excluded.add(rel)
                continue
            with open_guarded_parent(project_root, rel) as guard:
                data = guard.read_bytes()
            dst = staging_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            hashes[rel] = hashlib.sha256(data).hexdigest()
    return hashes, excluded


def _collect_staging_changes(
    staging_root: Path, initial_hashes: dict[str, str]
) -> tuple[list[dict[str, object]], str | None]:
    staging = staging_root.resolve()
    current_files: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(staging, followlinks=False, onerror=_raise_walk_error):
        if any(is_link_or_reparse_point(Path(dirpath) / d) for d in dirnames):
            return [], "staging_symlink_blocked"
        dirnames[:] = [d for d in dirnames if d != ".nexo_staging_data"]
        current_dir = Path(dirpath)
        for fname in filenames:
            target = current_dir / fname
            if is_link_or_reparse_point(target):
                return [], "staging_symlink_blocked"
            if not target.is_file():
                continue
            rel = target.relative_to(staging).as_posix()
            if not rel.startswith(".nexo_staging_data/"):
                current_files[rel] = target.read_bytes()

    changes: list[dict[str, object]] = []
    for rel, raw_bytes in sorted(current_files.items()):
        base_digest = initial_hashes.get(rel)
        if hashlib.sha256(raw_bytes).hexdigest() == base_digest:
            continue
        try:
            content = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return [], "staging_non_text_change"
        if "\x00" in content:
            return [], "staging_non_text_change"
        changes.append({"path": rel, "content": content, "operation": "replace" if base_digest else "create"})
    for rel in sorted(initial_hashes):
        if rel not in current_files:
            changes.append({"path": rel, "content": "", "operation": "delete"})
    return changes, None


def _build_staging_registry(
    task: SubAgentTask, tmp_path: Path, staging_root: Path, *, effective_profile: str, allowed_tuple: tuple[str, ...]
) -> tuple[RepoPatcher, ScopedToolRegistryView]:
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.filesystem_scope import FilesystemScopeResolver
    from nexo.inventory import ProjectInventory
    from nexo.project_context import ProjectContextManager
    from nexo.shell_runner import SafeShellRunner
    from nexo.tools import AgentToolRegistry

    staging_ctx = ProjectContextManager(staging_root, ".nexo_staging_data")
    staging_inv = ProjectInventory(
        project_context=staging_ctx, index_file=staging_ctx.profile.index_file, max_file_chars=4000
    )
    scope_store = ConversationScopeStore(tmp_path / "staging_scope")
    conv_scope = (
        scope_store.create("staging")
        .open_as_project(staging_root, data_root=scope_store.data_root)
        .with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    )
    scope_store.save(conv_scope)
    resolver = FilesystemScopeResolver(staging_ctx, conversation_scope=conv_scope, scope_store=scope_store)
    patcher = RepoPatcher(staging_ctx, risk_profile=effective_profile)
    reg = AgentToolRegistry(
        project_context=staging_ctx,
        inventory=staging_inv,
        patcher=patcher,
        shell_runner=SafeShellRunner(project_root=staging_root, timeout_seconds=10),
        filesystem_scope_resolver=resolver,
        conversation_scope_store=scope_store,
        risk_profile=effective_profile,
    )
    view = ScopedToolRegistryView(
        reg,
        allowed_tools=allowed_tuple,
        read_only=False,
        workspace_scope=task.workspace_scope,
        job_id=task.parent_job_id,
        staging_root=staging_root,
    )
    return patcher, view


def run_implementer_in_staging(
    task: SubAgentTask,
    *,
    project_root: Path,
    parent_registry: Any,
    parent_permission_mode: PermissionMode = PermissionMode.ASK,
    parent_mission_mode: str = "BUILD",
    parent_risk_profile: str | None = None,
    context_preview: str = "",
    execute_fn: Callable[[SubAgentTask, str, tuple[str, ...], ScopedToolRegistryView], dict] | None = None,
    model_caller: Any = None,
    model_alias: str = "local_default",
    budget: Any = None,
    cancel_event: threading.Event | None = None,
    observe_usage: SubagentUsageObserver | None = None,
) -> SubAgentResult:
    """Ejecuta un subagente implementador en un directorio staging aislado sin mutar el principal."""
    started_at = time.monotonic()
    mission = str(parent_mission_mode or "BUILD").strip().upper()
    if mission in READONLY_MODES or current_capabilities().read_only:
        return _blocked_subagent(
            task, reason="implementer_blocked_in_readonly_mode", summary="Implementador bloqueado en modo solo lectura."
        )
    if task.is_explorer or task.output_contract != "patch":
        return _blocked_subagent(
            task, reason="output_contract_violation", summary="El rol no tiene contrato de implementador."
        )
    parent_profile = (
        str(parent_risk_profile or getattr(parent_registry, "_risk_profile", "safe_auto") or "safe_auto")
        .strip()
        .lower()
    )
    if _RISK_PROFILE_RANK.get(parent_profile, 2) <= _RISK_PROFILE_RANK["plan_safe"]:
        return _blocked_subagent(
            task,
            reason="parent_risk_profile_readonly",
            summary="El perfil de riesgo padre no permite subagentes implementadores.",
        )
    reason = budget.execution_cutoff() if budget is not None else ""
    if reason:
        return _blocked_subagent(task, reason=reason, summary=f"Presupuesto compartido agotado ({reason}).")

    staging_allowed = frozenset(
        name
        for name in (
            (
                frozenset(task.allowed_tools)
                | ({"read_file", "write_file", "apply_file_diff"} if execute_fn is not None else set())
            )
            - frozenset(task.blocked_tools)
        )
        if name in IMPLEMENTER_STAGING_ALLOWED_TOOLS
        and name not in FORBIDDEN_SUBAGENT_TOOLS
        and not name.startswith(FORBIDDEN_EXPLORER_PREFIXES)
    )
    allowed_tuple = tuple(sorted(staging_allowed))
    root = Path(project_root).resolve()

    with TemporaryDirectory(prefix="nexo-subagent-staging-") as tmp_str:
        tmp_path = Path(tmp_str).resolve()
        staging_root = (tmp_path / "workspace").resolve()
        try:
            initial_hashes, excluded_paths = _copy_workspace_to_staging(root, staging_root, task.workspace_scope)
        except OperationCancelled:
            return _blocked_subagent(task, status="cancelled", reason="cancelled", summary="Copia cancelada.")
        except (OSError, MutationPathChangedError):
            return _blocked_subagent(
                task, reason="staging_manifest_unavailable", summary="No se pudo capturar la base."
            )
        effective_profile = (
            parent_profile
            if _RISK_PROFILE_RANK.get(parent_profile, 2) <= _RISK_PROFILE_RANK.get(task.risk_profile, 2)
            else task.risk_profile
        )
        staging_patcher, staging_view = _build_staging_registry(
            task, tmp_path, staging_root, effective_profile=effective_profile, allowed_tuple=allowed_tuple
        )

        depth_token = ACTIVE_SUBAGENT_DEPTH.set(ACTIVE_SUBAGENT_DEPTH.get() + 1)
        cancel_ctx = cancellation_scope(cancel_event) if cancel_event is not None else contextlib.nullcontext()
        try:
            with cancel_ctx:
                raise_if_cancelled()
                if execute_fn is not None:
                    raw = execute_fn(task, context_preview, allowed_tuple, staging_view) or {}
                elif model_caller is not None:
                    from nexo.subagent_runtime import build_model_subagent_executor

                    executor = build_model_subagent_executor(
                        model_caller,
                        model_alias=model_alias,
                        patch_materializer=staging_patcher.materialize_proposed_patch,
                        tool_registry=staging_view,
                        budget=budget,
                        observe_usage=observe_usage,
                    )
                    raw = executor(replace(task, allowed_tools=allowed_tuple), context_preview, allowed_tuple) or {}
                else:
                    return _blocked_subagent(
                        task, reason="missing_executor", summary="Sin ejecutor ni model_caller para staging."
                    )
                raise_if_cancelled()
        except OperationCancelled:
            return _blocked_subagent(
                task,
                status="cancelled",
                reason="cancelled",
                summary="Implementador en staging cancelado.",
                duration_ms=max(0, int((time.monotonic() - started_at) * 1000)),
            )
        except Exception as exc:  # noqa: BLE001
            return SubAgentResult(
                task_id=task.task_id,
                role=task.role,
                status="failed",
                summary=redact_sensitive_text(str(exc), 400),
                duration_ms=max(0, int((time.monotonic() - started_at) * 1000)),
            )
        finally:
            ACTIVE_SUBAGENT_DEPTH.reset(depth_token)

        duration_ms = max(0, int((time.monotonic() - started_at) * 1000))
        tools_used = tuple(str(t) for t in (raw.get("tools_used") or ()))
        out_of_scope = [t for t in tools_used if t not in staging_allowed or t in FORBIDDEN_SUBAGENT_TOOLS]
        if out_of_scope:
            return _blocked_subagent(
                task,
                reason="tool_out_of_scope",
                summary=f"Herramientas fuera de scope en staging: {', '.join(out_of_scope)}",
                tools_used=tools_used,
                duration_ms=duration_ms,
            )

        status = str(raw.get("status") or "completed")
        if status != "completed":
            return _blocked_subagent(
                task,
                status=status if status in {"blocked", "failed", "cancelled"} else "blocked",
                reason=str(raw.get("blocked_reason") or "staging_execution_incomplete"),
                summary=str(raw.get("summary") or "El implementador no terminó."),
                tools_used=tools_used,
                duration_ms=duration_ms,
            )
        try:
            staging_changes, scan_err = _collect_staging_changes(staging_root, initial_hashes)
        except (OSError, MutationPathChangedError):
            return _blocked_subagent(task, reason="staging_manifest_unavailable", summary="No se pudo leer la copia.")
        if scan_err:
            return _blocked_subagent(
                task,
                reason=scan_err,
                summary="El cambio de staging contiene un tipo de archivo no admitido.",
                tools_used=tools_used,
                duration_ms=duration_ms,
            )

        raw_patch = raw.get("proposed_patch") if isinstance(raw.get("proposed_patch"), dict) else None
        for path in _patch_paths(raw_patch) if raw_patch else []:
            if _path_escapes_workspace(path, task.workspace_scope) or is_secret_or_sensitive_target(
                path, project_root=root
            ):
                return _blocked_subagent(
                    task,
                    reason="workspace_scope_violation",
                    summary=f"Patch propuesto fuera de workspace_scope o ruta sensible: {path}",
                    tools_used=tools_used,
                    duration_ms=duration_ms,
                )

        if staging_changes:
            proposed_patch: JsonDict = {
                "changes": staging_changes,
                "origin_request": redact_sensitive_text(task.objective, 400),
            }
        elif raw_patch is not None:
            proposed_patch = dict(raw_patch)
        else:
            proposed_patch = {"changes": [], "origin_request": redact_sensitive_text(task.objective, 400)}

        affected = tuple(
            dict.fromkeys(
                _normalize_rel(p)
                for p in ([c["path"] for c in staging_changes] + _patch_paths(proposed_patch))
                if _normalize_rel(p)
            )
        )
        for path in affected:
            if (
                _path_escapes_workspace(path, task.workspace_scope)
                or is_secret_or_sensitive_target(path, project_root=root)
                or any(path == blocked or path.startswith(blocked + "/") for blocked in excluded_paths)
            ):
                return _blocked_subagent(
                    task,
                    reason="workspace_scope_violation",
                    summary=f"Cambio en staging fuera de workspace_scope: {path}",
                    tools_used=tools_used,
                    duration_ms=duration_ms,
                )

        if not affected:
            return SubAgentResult(
                task_id=task.task_id,
                role=task.role,
                status="completed",
                summary=redact_sensitive_text(str(raw.get("summary", ""))),
                findings=tuple(redact_sensitive_text(str(f)) for f in (raw.get("findings") or ())),
                tools_used=tools_used,
                audit_log=("staging=isolated", "no_patch"),
                duration_ms=duration_ms,
                delivery_state="delivered" if raw.get("delivery_state") == "delivered" else "not_delivered",
            )
        proposal = StagedSubAgentProposal(
            subagent_id=task.task_id,
            objective=task.objective,
            affected_files=affected,
            proposed_patch=proposed_patch,
            base_file_hashes={path: initial_hashes.get(path, "") for path in affected},
            technical_justification=str(
                raw.get("technical_justification") or raw.get("summary") or "Propuesta en staging"
            ),
            dependencies=tuple(str(d) for d in (raw.get("dependencies") or ())),
            tests_executed=tuple(dict(t) for t in (raw.get("tests_executed") or ()) if isinstance(t, dict)),
            identified_risks_and_conflicts=tuple(str(r) for r in (raw.get("identified_risks_and_conflicts") or ())),
        )
        tokens_used = int(raw.get("tokens_used") or 0) if isinstance(raw.get("tokens_used"), int) else 0
        if budget is not None and tokens_used > 0 and callable(getattr(budget, "record_tokens", None)):
            budget.record_tokens(tokens_used)

        return SubAgentResult(
            task_id=task.task_id,
            role=task.role,
            status="completed",
            findings=tuple(redact_sensitive_text(str(f)) for f in (raw.get("findings") or ())),
            proposed_patch=proposed_patch,
            tools_used=tools_used,
            summary=redact_sensitive_text(str(raw.get("summary", ""))),
            audit_log=(
                "staging=isolated",
                f"permission_mode={parent_permission_mode.value}",
                f"affected_files={','.join(affected)}",
            ),
            staged_proposal=proposal.to_dict(),
            delivery_state="delivered" if raw.get("delivery_state") == "delivered" else "not_delivered",
            tokens_used=tokens_used,
            duration_ms=duration_ms,
        )


@dataclass(frozen=True)
class ReconciliationResult:
    accepted_proposals: tuple[StagedSubAgentProposal, ...]
    conflicting_files: tuple[str, ...]
    stale_subagents: tuple[str, ...] = ()
    conflict_details: tuple[str, ...] = ()

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicting_files or self.stale_subagents)


def _proposal_patch(proposal: StagedSubAgentProposal) -> PendingPatch | None:
    try:
        patch = PendingPatch.from_dict(proposal.proposed_patch)
    except ValueError:
        return None
    if patch is None or any(path != _normalize_rel(path) or _path_escapes_workspace(path) for path in patch.paths):
        return None
    if set(patch.paths) != set(proposal.affected_files) or set(patch.paths) != set(proposal.base_file_hashes):
        return None
    targets = [os.path.normcase(path) for change in patch.changes for path in (change.path, change.new_path) if path]
    return patch if len(targets) == len(set(targets)) else None


def _line_edits(base: list[str], variant: str) -> set[tuple[int, int, tuple[str, ...]]]:
    lines = variant.splitlines(keepends=True)
    return {
        (start, end, tuple(lines[first:last]))
        for tag, start, end, first, last in SequenceMatcher(None, base, lines).get_opcodes()
        if tag != "equal"
    }


def _merge_staged_text(base: str, variants: list[str]) -> str | None:
    """Combine disjoint line edits against one exact base; ties return to the parent."""
    lines = base.splitlines(keepends=True)
    edits: set[tuple[int, int, tuple[str, ...]]] = set()
    for variant in variants:
        edits.update(_line_edits(lines, variant))
    merged: list[str] = []
    previous_end = 0
    previous_start = -1
    for start, end, replacement in sorted(edits):
        if start < previous_end or start == previous_start:
            return None
        merged.extend(lines[previous_end:start])
        merged.extend(replacement)
        previous_start, previous_end = start, end
    merged.extend(lines[previous_end:])
    return "".join(merged)


def _combine_staged_file(
    root: Path, path: str, base_hash: str, versions: list[ProposedFileChange]
) -> ProposedFileChange | None:
    if not base_hash or any(change.operation != PatchOperation.REPLACE for change in versions):
        return None
    try:
        with open_guarded_parent(root, path) as guard:
            raw = guard.read_bytes(max_bytes=256 * 1024)
        if hashlib.sha256(raw).hexdigest() != base_hash or bytes(1) in raw:
            return None
        base = raw.decode("utf-8")
    except (OSError, UnicodeError, MutationPathChangedError):
        return None
    variants = [change.content for change in versions]
    if base.count("\n") > 4_000 or any(
        len(variant) > 256 * 1024 or variant.count("\n") > 4_000 or chr(0) in variant for variant in variants
    ):
        return None
    merged = _merge_staged_text(base, variants)
    return replace(versions[0], content=merged) if merged is not None else None


def reconcile_staged_proposals(
    proposals: tuple[StagedSubAgentProposal, ...] | list[StagedSubAgentProposal],
    *,
    project_root: Path,
) -> ReconciliationResult:
    """Reconcile changes on a common manifest and give contested paths back to the parent."""
    root = Path(project_root).resolve()
    patches: dict[str, PendingPatch] = {}
    by_file: dict[str, list[StagedSubAgentProposal]] = {}
    stale_ids: set[str] = set()
    details: list[str] = []

    for proposal in proposals:
        sid = proposal.subagent_id
        patch = _proposal_patch(proposal)
        if patch is None or sid in patches or sid in stale_ids:
            stale_ids.add(sid)
            details.append(f"manifiesto inválido para {sid}")
            continue
        patches[sid] = patch
        try:
            current = hash_paths(root, patch.paths)
        except (OSError, MutationPathChangedError):
            current = {}
        if current != proposal.base_file_hashes:
            stale_ids.add(sid)
            details.append(f"base obsoleta para {sid}")
        for path in patch.paths:
            by_file.setdefault(os.path.normcase(path), []).append(proposal)

    conflicting: set[str] = set()
    overlapping: set[str] = set()
    composed: dict[str, ProposedFileChange] = {}
    for key, owners in by_file.items():
        if len(owners) < 2:
            continue
        overlapping.update(item.subagent_id for item in owners)
        path = next(path for path in owners[0].affected_files if os.path.normcase(path) == key)
        versions = [change for owner in owners for change in patches[owner.subagent_id].changes if change.path == path]
        digest = owners[0].base_file_hashes[path]
        merged = (
            _combine_staged_file(root, path, digest, versions)
            if len(versions) == len(owners)
            and all(item.subagent_id not in stale_ids and item.base_file_hashes.get(path) == digest for item in owners)
            else None
        )
        if merged is None:
            conflicting.add(path)
            details.append(f"conflicto de edición en {path}")
        else:
            composed[path] = merged

    accepted = tuple(
        item for item in proposals if item.subagent_id not in stale_ids and item.subagent_id not in overlapping
    )
    if overlapping and not conflicting and not (overlapping & stale_ids):
        inputs = tuple(item for item in proposals if item.subagent_id in overlapping)
        changes: dict[str, ProposedFileChange] = {}
        hashes: dict[str, str] = {}
        for item in inputs:
            hashes.update(item.base_file_hashes)
            for change in patches[item.subagent_id].changes:
                changes[change.path] = composed.get(change.path, change)
        patch = PendingPatch(changes=tuple(changes.values()))
        ast_ok, reason = _validate_patch_ast(patch)
        if ast_ok:
            ids = tuple(item.subagent_id for item in inputs)
            accepted += (
                StagedSubAgentProposal(
                    subagent_id="+".join(ids),
                    objective="Reconciliar propuestas sobre la misma base",
                    affected_files=patch.paths,
                    proposed_patch=patch.to_dict(),
                    base_file_hashes=hashes,
                    technical_justification="Se combinaron ediciones disjuntas verificadas contra el manifiesto.",
                    dependencies=ids,
                    identified_risks_and_conflicts=("multi_file_reconciliation",),
                ),
            )
        else:
            conflicting.update(composed)
            details.append(reason)

    return ReconciliationResult(
        accepted_proposals=accepted,
        conflicting_files=tuple(sorted(conflicting)),
        stale_subagents=tuple(sorted(stale_ids)),
        conflict_details=tuple(details),
    )


@dataclass(frozen=True)
class ProposalRiskAssessment:
    risk_level: str  # low | moderate | high | prohibited
    requires_approval: bool
    strict: bool
    confirmation_token: str = ""
    ast_checked: bool = False
    ast_valid: bool = True
    reason: str = ""


@dataclass(frozen=True)
class ProposalIntegrationResult:
    status: str  # applied | awaiting_approval | blocked
    risk_level: str
    reason: str = ""
    strict: bool = False
    confirmation_token: str = ""
    applied_paths: tuple[str, ...] = ()
    audit_record: JsonDict | None = None


def _prohibited_assessment(reason: str) -> ProposalRiskAssessment:
    return ProposalRiskAssessment(risk_level="prohibited", requires_approval=False, strict=True, reason=reason)


def _blocked_integration(
    reason: str,
    *,
    risk_level: str = "moderate",
    strict: bool = False,
    confirmation_token: str = "",
    audit_record: JsonDict | None = None,
) -> ProposalIntegrationResult:
    return ProposalIntegrationResult(
        status="blocked",
        risk_level=risk_level,
        reason=reason,
        strict=strict,
        confirmation_token=confirmation_token,
        audit_record=audit_record,
    )


def _validate_patch_ast(pending_patch: PendingPatch) -> tuple[bool, str]:
    for change in pending_patch.changes:
        if not change.path.lower().endswith(".py") or change.operation.value == "delete":
            continue
        try:
            ast.parse(change.content)
        except SyntaxError as exc:
            return False, f"ast_error:{change.path}:{exc.lineno}"
    return True, ""


def _build_permission_action_for_patch(pending_patch: PendingPatch) -> tuple[PermissionAction, bool, bool]:
    has_delete = any(c.operation.value == "delete" for c in pending_patch.changes)
    has_rename = any(c.operation.value == "rename" for c in pending_patch.changes)
    sensitive = any(_is_critical_mutation_target(c.path) for c in pending_patch.changes)
    hook_gov = any(_is_hook_governance_target(c.path) for c in pending_patch.changes)
    if has_delete:
        action = PermissionAction.delete("subagent_patch_integrate", external=False)
    elif has_rename:
        action = PermissionAction.move("subagent_patch_integrate", external=False, overwrite=False)
    else:
        action = PermissionAction.mutate("subagent_patch_integrate", external=False, overwrite=False)
    extra: dict[str, Any] = {"sensitive": sensitive}
    if "human_only" in getattr(PermissionAction, "__dataclass_fields__", {}):
        extra["human_only"] = hook_gov
    return replace(action, **extra), sensitive, hook_gov


def assess_proposal_risk(
    proposal: StagedSubAgentProposal,
    *,
    patcher: RepoPatcher,
    permission_mode: PermissionMode = PermissionMode.ASK,
) -> ProposalRiskAssessment:
    """Clasifica el riesgo en 4 niveles (bajo, moderado, alto, prohibido) consumiendo P1 + RepoPatcher."""
    pending_patch = _proposal_patch(proposal)
    if pending_patch is None:
        return _prohibited_assessment("empty_or_invalid_proposal")
    for change in pending_patch.changes:
        if _path_escapes_workspace(change.path) or (change.new_path and _path_escapes_workspace(change.new_path)):
            return _prohibited_assessment("workspace_escape_prohibited")

    action, is_critical, is_hook_gov = _build_permission_action_for_patch(pending_patch)
    perm_decision = PermissionModePolicy(permission_mode).decide(action)
    patch_risk: RiskDecision = patcher.assess(pending_patch)
    if patch_risk.denied or is_hook_gov or getattr(perm_decision.disposition, "value", "") == "block":
        return _prohibited_assessment("policy_denied" if patch_risk.denied else "prohibited_target")

    ast_ok, ast_err = _validate_patch_ast(pending_patch)
    mode = PermissionMode.parse(permission_mode)
    token = patch_risk.confirmation_token or (
        proposal.affected_files[0] if proposal.affected_files else proposal.subagent_id
    )
    has_delete = any(c.operation.value == "delete" for c in pending_patch.changes)
    if (
        is_critical
        or has_delete
        or len(proposal.affected_files) >= 5
        or patch_risk.confirmation_policy == "confirm_strict"
        or perm_decision.strict
    ):
        return ProposalRiskAssessment(
            risk_level="high",
            requires_approval=mode is not PermissionMode.AUTOMATIC,
            strict=True,
            confirmation_token=token,
            ast_checked=True,
            ast_valid=ast_ok,
            reason=ast_err or patch_risk.reason or perm_decision.reason or "high_risk_critical_change",
        )

    notes_joined = " ".join(proposal.identified_risks_and_conflicts).lower()
    is_moderate = (
        len(proposal.affected_files) > 1
        or any(c.operation.value == "rename" for c in pending_patch.changes)
        or "multi_file" in notes_joined
        or "refactor" in notes_joined
        or patch_risk.risk_class in {RiskClass.SHELL_BUILD_TOOL, RiskClass.SHELL_GIT_WRITE}
    )
    requires_approval = mode is PermissionMode.ASK
    default_reason = (
        "moderate_risk_reinforced_validation" if is_moderate else (perm_decision.reason or "low_risk_scoped_change")
    )
    return ProposalRiskAssessment(
        risk_level="moderate" if is_moderate else "low",
        requires_approval=requires_approval,
        strict=False,
        confirmation_token=token if requires_approval else "",
        ast_checked=True,
        ast_valid=ast_ok,
        reason=ast_err or default_reason,
    )


def _emit_integration_event(event_bus: Any, *, event_type: str, job_id: str, severity: str, payload: JsonDict) -> None:
    if event_bus is None or not callable(getattr(event_bus, "emit", None)):
        return
    event_bus.emit(
        AgentEvent(
            event_type=event_type,
            source="subagent_orchestration",
            job_id=job_id,
            severity=severity,
            payload=payload,
        )
    )


def integrate_staged_proposal(
    proposal: StagedSubAgentProposal,
    *,
    project_root: Path,
    patcher: RepoPatcher,
    permission_mode: PermissionMode = PermissionMode.ASK,
    parent_reviewed: bool = False,
    approved: bool = False,
    confirmation_token: str = "",
    approved_digest: str = "",
    owner_job_id: str = "",
    event_bus: Any = None,
    shell_runner: Any = None,
) -> ProposalIntegrationResult:
    """Valida hashes base, AST, digest y aprobacion proporcional al riesgo antes de aplicar un patch."""
    if not parent_reviewed:
        return _blocked_integration("parent_review_required")
    if approved_digest and approved_digest != proposal.proposal_digest:
        return _blocked_integration("approval_invalidated_patch_changed", risk_level="high")
    pending_patch = _proposal_patch(proposal)
    if pending_patch is None:
        return _blocked_integration("empty_or_invalid_proposal", risk_level="prohibited")

    root = Path(project_root).resolve()
    if root != patcher.project_context.profile.root_path.resolve() or current_capabilities().read_only:
        return _blocked_integration("parent_authority_required", risk_level="prohibited")
    try:
        current_hashes = hash_paths(root, pending_patch.paths)
    except (OSError, MutationPathChangedError):
        return _blocked_integration("unsafe_base_path", risk_level="prohibited")
    if current_hashes != proposal.base_file_hashes:
        return _blocked_integration("stale_base_file_hash")

    assessment = assess_proposal_risk(proposal, patcher=patcher, permission_mode=permission_mode)
    if assessment.risk_level == "prohibited":
        audit = build_delegation_audit_record(
            parent_id=owner_job_id or proposal.subagent_id,
            mission_mode="BUILD",
            permission_mode=PermissionMode.parse(permission_mode).value,
            approval_outcomes=[{"subagent_id": proposal.subagent_id, "risk": "prohibited", "status": "blocked"}],
        )
        _emit_integration_event(
            event_bus,
            event_type="subagent_proposal_blocked",
            job_id=owner_job_id or proposal.subagent_id,
            severity="warning",
            payload=audit,
        )
        return _blocked_integration(assessment.reason, risk_level="prohibited", audit_record=audit)

    if not assessment.ast_valid:
        return _blocked_integration("ast_validation_failed", risk_level=assessment.risk_level)

    mode = PermissionMode.parse(permission_mode)
    if assessment.requires_approval:
        if not approved:
            return ProposalIntegrationResult(
                status="awaiting_approval",
                risk_level=assessment.risk_level,
                reason=assessment.reason,
                strict=assessment.strict,
                confirmation_token=assessment.confirmation_token,
            )
        if assessment.strict and not matches_strict_token(confirmation_token, assessment.confirmation_token):
            return _blocked_integration(
                "invalid_strict_confirmation_token",
                risk_level=assessment.risk_level,
                strict=True,
                confirmation_token=assessment.confirmation_token,
            )

        if not approved_digest:
            return _blocked_integration("approval_digest_required", risk_level=assessment.risk_level)

    from nexo.hooks import run_post_patch_hooks, run_pre_patch_hooks

    raise_if_cancelled()
    pre = run_pre_patch_hooks(patcher.project_context, pending_patch, shell_runner=shell_runner, job_id=owner_job_id)
    if pre.blocked:
        return _blocked_integration(pre.blocked_reason or "pre_patch_hook_denied", risk_level=assessment.risk_level)
    raise_if_cancelled()
    patch_risk = patcher.assess(pending_patch)
    try:
        applied = patcher.apply(
            pending_patch,
            owner_job_id=owner_job_id or proposal.subagent_id,
            expected_base_hashes=proposal.base_file_hashes,
        )
    except (MutationPathChangedError, WorkspaceLockConflict):
        return _blocked_integration("stale_or_locked_base", risk_level=assessment.risk_level)
    except UnicodeDecodeError:
        return _blocked_integration("staging_non_text_base", risk_level=assessment.risk_level)
    patcher.record_apply(
        pending_patch,
        applied,
        pre_hashes=proposal.base_file_hashes,
        applied_by=f"subagent:{proposal.subagent_id}",
        risk_decision=patch_risk,
        job_id=owner_job_id,
        payload_digest=proposal.proposal_digest,
    )
    run_post_patch_hooks(
        patcher.project_context,
        pending_patch,
        applied_paths=applied.applied_paths,
        shell_runner=shell_runner,
        job_id=owner_job_id,
    )
    audit = build_delegation_audit_record(
        parent_id=owner_job_id or proposal.subagent_id,
        mission_mode="BUILD",
        permission_mode=mode.value,
        approval_outcomes=[
            {
                "subagent_id": proposal.subagent_id,
                "risk": assessment.risk_level,
                "status": "applied",
                "digest": proposal.proposal_digest,
                "strict": assessment.strict,
                "automatic_audit": mode is PermissionMode.AUTOMATIC and assessment.risk_level == "high",
            }
        ],
        integrated_paths=applied.applied_paths,
    )
    _emit_integration_event(
        event_bus,
        event_type="subagent_proposal_integrated",
        job_id=owner_job_id or proposal.subagent_id,
        severity="warning" if assessment.risk_level == "high" else "info",
        payload=audit,
    )
    return ProposalIntegrationResult(
        status="applied",
        risk_level=assessment.risk_level,
        reason=assessment.reason,
        strict=assessment.strict,
        confirmation_token=assessment.confirmation_token,
        applied_paths=applied.applied_paths,
        audit_record=audit,
    )
