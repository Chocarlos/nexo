"""Workspace mutations and patch lifecycle methods of the tool registry."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo.agent_action_patching import prepare_registry_patch_gate, record_automatic_patch_restore
from nexo.approval_tokens import matches_strict_token
from nexo.file_mutation import FileMutationResult, FileMutationService, MutationOwner
from nexo.filesystem_scope import FilesystemScopeResolver, MutationPathChangedError
from nexo.input_validation import require_bool
from nexo.inventory import ProjectInventory
from nexo.patcher import PatchOperation, PatchSnapshot, PendingPatch, RepoPatcher, WorkspaceLockConflict
from nexo.patcher_paths import LinkTraversalError
from nexo.permission_policy import PermissionAction, PermissionDecision, PermissionModePolicy
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.tools_runtime_views import ToolResult

if TYPE_CHECKING:
    from nexo.conversation_scope import ConversationScopeStore
PROJECT_OPEN_REFUSED_PREFIX = "No pude abrir el proyecto"


def _mutation_tool_result(result: FileMutationResult) -> ToolResult:
    requires_approval = result.requires_approval
    return ToolResult(
        result.action,
        "ok" if result.ok else ("blocked" if requires_approval or result.status == "blocked" else "failed"),
        result.message,
        {
            **result.artifacts,
            "preview": result.preview,
            "strict": result.strict,
            "status": result.status,
        },
        requires_approval=requires_approval,
        blocked_reason=(
            "permission_approval_required"
            if requires_approval
            else str(result.artifacts.get("blocked_reason", "") or result.status)
        ),
    )


def _verification_artifact(report: Any) -> dict[str, object]:
    return {
        "passed": bool(report.passed),
        "structural": getattr(report.structural, "status", ""),
        "semantic": getattr(report.semantic, "status", ""),
        "semantic_attempted": bool(getattr(report.semantic, "attempted", False)),
    }


# Perfiles de riesgo bajo los que un patch 'confirm' (no estricto) sobre un
# FILE_WRITE/FILE_CREATE no destructivo puede auto-aplicarse sin aprobacion
# explicita. Fuera de estos perfiles, 'confirm' exige approved=True: alinea la
# capa de tools con autonomy_policy (que devuelve CONFIRM para apply_patch).
_AUTO_PATCH_PROFILES = {"developer", "full_auto_dev"}


def _safe_auto_patch_allowed(pending_patch: PendingPatch, decision: Any, *, risk_profile: str = "safe_auto") -> bool:
    policy = str(getattr(decision, "confirmation_policy", ""))
    if policy == "deny":
        # 'deny' es un bloqueo duro: nunca se auto-aplica ni se desbloquea por
        # aprobacion. Sin este corte, una decision FILE_WRITE/FILE_CREATE con
        # policy 'deny' caia por el final de la funcion y devolvia True.
        return False
    if policy == "auto_approve":
        return True
    # 'confirm' solo se auto-aplica bajo el perfil mas permisivo. En safe_auto y
    # demas perfiles un patch 'confirm' pausa para aprobacion (no es silencioso).
    if str(risk_profile or "").strip().lower() not in _AUTO_PATCH_PROFILES:
        return False
    risk_value = str(getattr(getattr(decision, "risk_class", ""), "value", getattr(decision, "risk_class", "")))
    if risk_value not in {"FILE_WRITE", "FILE_CREATE"}:
        return False
    for change in pending_patch.changes:
        if change.operation in {PatchOperation.DELETE, PatchOperation.RENAME}:
            return False
    return policy != "confirm_strict"


class WritePatchTools:
    """Workspace mutations and patch lifecycle methods of the tool registry."""

    if TYPE_CHECKING:
        _last_snapshot: PatchSnapshot | None
        _risk_profile: str
        add_working_directory_callback: Callable[[Path], str] | None
        conversation_scope_store: ConversationScopeStore | None
        file_mutation_service: FileMutationService
        filesystem_scope_resolver: FilesystemScopeResolver
        inventory: ProjectInventory
        max_output_chars: int
        open_as_project_callback: Callable[[Path], str] | None
        patcher: RepoPatcher
        project_context: ProjectContextManager
        verifier: PostPatchVerifier | None

    def write_file(
        self, path: str, content: str, approved: bool = False, owner: MutationOwner | None = None
    ) -> ToolResult:
        return _mutation_tool_result(
            self.file_mutation_service.write_file(path, content, approved=bool(approved), owner=owner)
        )

    def apply_file_diff(
        self, path: str, diff: str, approved: bool = False, owner: MutationOwner | None = None
    ) -> ToolResult:
        return _mutation_tool_result(
            self.file_mutation_service.apply_file_diff(path, diff, approved=bool(approved), owner=owner)
        )

    def multi_edit_file(
        self,
        path: str,
        edits: list[object],
        expected_sha256: str,
        approved: bool = False,
        owner: MutationOwner | None = None,
    ) -> ToolResult:
        return _mutation_tool_result(
            self.file_mutation_service.multi_edit_file(path, edits, expected_sha256, approved=approved, owner=owner)
        )

    def move_path(
        self, source: str, destination: str, approved: bool = False, owner: MutationOwner | None = None
    ) -> ToolResult:
        return _mutation_tool_result(
            self.file_mutation_service.move_path(source, destination, approved=bool(approved), owner=owner)
        )

    def rename_path(
        self, path: str, new_name: str, approved: bool = False, owner: MutationOwner | None = None
    ) -> ToolResult:
        return _mutation_tool_result(
            self.file_mutation_service.rename_path(path, new_name, approved=bool(approved), owner=owner)
        )

    def delete_path(self, path: str, approved: bool = False, owner: MutationOwner | None = None) -> ToolResult:
        return _mutation_tool_result(self.file_mutation_service.delete_path(path, approved=bool(approved), owner=owner))

    def add_working_directory(self, path: str, approved: bool = False) -> ToolResult:
        return self._working_directory_result(path, approved=approved, open_as_project=False)

    def open_as_project(self, path: str, approved: bool = False) -> ToolResult:
        return self._working_directory_result(path, approved=approved, open_as_project=True)

    def _working_directory_result(self, path: str, *, approved: bool, open_as_project: bool) -> ToolResult:
        scope = self.filesystem_scope_resolver.conversation_scope
        scope_store = self.conversation_scope_store
        if scope is None or scope_store is None:
            return ToolResult(
                "open_as_project" if open_as_project else "add_working_directory",
                "blocked",
                blocked_reason="conversation_scope_required",
            )
        automatic = scope.permission_mode.value == "automatic"
        if not approved and not automatic:
            return ToolResult(
                "open_as_project" if open_as_project else "add_working_directory",
                "blocked",
                f"Confirmar {'abrir como proyecto' if open_as_project else 'anadir carpeta'}: {path}",
                {"path": path, "preview": path},
                requires_approval=True,
                blocked_reason="working_directory_requires_approval",
            )
        target = Path(path).expanduser().resolve()
        callback = self.open_as_project_callback if open_as_project else self.add_working_directory_callback
        if callback is not None:
            message = callback(target)
            if open_as_project and str(message).startswith(PROJECT_OPEN_REFUSED_PREFIX):
                # NEXO-2a4.23: un rechazo (p. ej. limite de repos activos) no se reporta como "ok".
                return ToolResult(
                    "open_as_project",
                    "blocked",
                    message,
                    {"path": str(target), "project": True},
                    blocked_reason="project_open_refused",
                )
        else:
            updated = scope_store.update(
                scope.conversation_id,
                lambda current: (
                    current.open_as_project(target, data_root=scope_store.data_root)
                    if open_as_project
                    else (
                        current.with_primary_working_directory(target)
                        if current.primary_working_directory is None
                        else current.with_additional_working_directory(target)
                    )
                ),
            )
            self.filesystem_scope_resolver.conversation_scope = updated
            message = f"Contexto actualizado: {target}"
        return ToolResult(
            "open_as_project" if open_as_project else "add_working_directory",
            "ok",
            message,
            {"path": str(target), "project": open_as_project},
        )

    def propose_patch(self, pending_patch: PendingPatch | None = None, response_text: str = "") -> ToolResult:
        patch = pending_patch or self.patcher.extract(response_text)
        if patch is None:
            return ToolResult("propose_patch", "blocked", blocked_reason="no_patch")
        decision = self.patcher.assess(patch)
        patch = patch.with_confirmation(
            risk_class=decision.risk_class.value,
            confirmation_policy=decision.confirmation_policy,
            confirmation_token=decision.confirmation_token,
        )
        return ToolResult(
            "propose_patch", "ok", "Patch preparado.", {"pending_patch": patch.to_dict(), "paths": list(patch.paths)}
        )

    def preview_patch(self, pending_patch: PendingPatch) -> ToolResult:
        return ToolResult("preview_patch", "ok", self.patcher.preview(pending_patch, max_chars=self.max_output_chars))

    def classify_patch_risk(self, pending_patch: PendingPatch) -> ToolResult:
        decision = self.patcher.assess(pending_patch)
        return ToolResult(
            "classify_patch_risk",
            "ok",
            decision.confirmation_policy,
            {
                "risk_class": decision.risk_class.value,
                "confirmation_policy": decision.confirmation_policy,
                "confirmation_token": decision.confirmation_token,
            },
            requires_approval=decision.confirmation_policy != "auto_approve",
        )

    @staticmethod
    def _mutation_blocked(tool: str, exc: Exception, **extra: Any) -> ToolResult:
        return ToolResult(
            tool,
            "blocked",
            str(exc),
            {**extra, "reason": "mutation_path_changed"},
            blocked_reason="mutation_path_changed",
        )

    def apply_patch(
        self,
        pending_patch: PendingPatch,
        *,
        approved: bool = False,
        confirmation_token: str = "",
    ) -> ToolResult:
        approved = require_bool(approved, field="approved")
        patch, decision, blocked = prepare_registry_patch_gate(
            self.patcher,
            pending_patch,
            self.filesystem_scope_resolver,
            approved=approved,
            confirmation_token=confirmation_token,
            safe_auto_fn=lambda p, d: _safe_auto_patch_allowed(p, d, risk_profile=self._risk_profile),
        )
        if blocked is not None:
            status, message, artifacts, req_approval, blocked_reason = blocked
            return ToolResult(
                "apply_patch", status, message, artifacts, requires_approval=req_approval, blocked_reason=blocked_reason
            )
        assert patch is not None and decision is not None
        try:
            snapshot = self.patcher.snapshot(patch)
            self._last_snapshot = snapshot
            # WIRING:P3
            from nexo.hooks import apply_registry_patch_with_hooks

            applied, hook_block, record = apply_registry_patch_with_hooks(self, patch, decision)
            if hook_block is not None:
                return hook_block
        except WorkspaceLockConflict as exc:
            return ToolResult("apply_patch", "blocked", str(exc), {"paths": list(patch.paths)})
        except (MutationPathChangedError, LinkTraversalError) as exc:
            return self._mutation_blocked("apply_patch", exc, paths=list(patch.paths))
        report = self.verifier.verify(applied_paths=applied.applied_paths) if self.verifier else None
        if report is not None:
            self.patcher.mark_record_validation("PASS" if report.passed else "FAIL")
        if report is not None and not report.passed:
            try:
                restored = self.patcher.restore(snapshot, expected_hashes=applied.post_hashes or None)
            except (MutationPathChangedError, WorkspaceLockConflict):
                self.patcher.mark_record_rollback(status="rollback_failed", reason="workspace_changed")
                return ToolResult(
                    "apply_patch",
                    "failed",
                    "La validación falló y el workspace cambió. Se conservaron las ediciones posteriores.",
                    {"paths": list(patch.paths)},
                    blocked_reason="verification_failed_workspace_changed",
                )
            self.patcher.mark_record_rollback(status="rolled_back", reason="verify_patch_failed")
            return ToolResult(
                "apply_patch",
                "failed",
                "Patch revertido porque fallo post-patch verification.",
                {
                    "applied_paths": list(applied.applied_paths),
                    "restored_paths": list(restored.applied_paths),
                    "verification": _verification_artifact(report),
                },
                blocked_reason="verification_failed",
            )
        self.inventory.refresh(force=True)
        verification = _verification_artifact(report) if report is not None else {"passed": True, "semantic": "SKIP"}
        return ToolResult(
            "apply_patch",
            "ok",
            "Patch aplicado y verificado.",
            {
                "applied_paths": list(applied.applied_paths),
                "verification": verification,
                "reason": decision.reason,
                **({"patch_id": record.patch_id} if record is not None and isinstance(record.patch_id, str) else {}),
            },
        )

    def rollback_patch(self, *, approved: bool = False, confirmation_token: str = "") -> ToolResult:
        approved = require_bool(approved, field="approved")
        permission = self._permission_decision(
            PermissionAction.mutate("rollback_patch", external=False, overwrite=True)
        )
        automatic = permission is not None and permission.bypass_internal_sandbox
        if (
            permission is not None
            and permission.strict
            and not automatic
            and not matches_strict_token(
                confirmation_token,
                "rollback",
            )
        ):
            return ToolResult(
                "rollback_patch",
                "blocked",
                "La confirmacion estricta requiere el token exacto.",
                {"confirmation_token": "rollback", "confirmation_policy": "confirm_strict"},
                requires_approval=True,
                blocked_reason="confirm_strict_token_required",
            )
        if not automatic and not approved:
            return ToolResult(
                "rollback_patch",
                "blocked",
                "Rollback requiere aprobacion explicita.",
                {"risk_class": "FILE_WRITE", "reason": "rollback_requires_approval"},
                requires_approval=True,
                blocked_reason="rollback_requires_approval",
            )
        if self._last_snapshot is None:
            return ToolResult("rollback_patch", "blocked", "No hay snapshot reciente.", blocked_reason="no_snapshot")
        if automatic:
            record_automatic_patch_restore(self.project_context, "rollback_patch", self._last_snapshot.paths)
        try:
            restored = self.patcher.restore(self._last_snapshot)
        except (MutationPathChangedError, LinkTraversalError) as exc:
            return self._mutation_blocked("rollback_patch", exc)
        return ToolResult(
            "rollback_patch", "ok", "Rollback aplicado.", {"restored_paths": list(restored.applied_paths)}
        )

    def restore_patch(
        self,
        *,
        patch_id: str = "",
        approved: bool = False,
        confirmation_token: str = "",
        path: str = "",
        hunk_index: int | None = None,
        hunk_fingerprint: str = "",
    ) -> ToolResult:
        # GAP-NEXO-004: restore gated desde snapshot persistido. El gate de
        # aprobacion es doble: el backstop central de execute() (superficies
        # externas) + esta verja explicita. En Automatico la politica central
        # elimina las aprobaciones, incluido el restore.
        approved = require_bool(approved, field="approved")
        permission = self._permission_decision(PermissionAction.mutate("restore_patch", external=False, overwrite=True))
        automatic = permission is not None and permission.bypass_internal_sandbox
        strict_token = f"restore {str(patch_id or '').strip()}".strip()
        if (
            permission is not None
            and permission.strict
            and not automatic
            and not matches_strict_token(
                confirmation_token,
                strict_token,
            )
        ):
            return ToolResult(
                "restore_patch",
                "blocked",
                "La confirmacion estricta requiere el token exacto.",
                {
                    "patch_id": str(patch_id),
                    "confirmation_token": strict_token,
                    "confirmation_policy": "confirm_strict",
                },
                requires_approval=True,
                blocked_reason="confirm_strict_token_required",
            )
        if not automatic and not approved:
            return ToolResult(
                "restore_patch",
                "blocked",
                "Restore requiere aprobacion explicita.",
                {"patch_id": str(patch_id), "reason": "restore_requires_approval"},
                requires_approval=True,
                blocked_reason="restore_requires_approval",
            )
        pid = str(patch_id or "").strip()
        if not pid:
            return ToolResult(
                "restore_patch",
                "blocked",
                "patch_id requerido.",
                blocked_reason="patch_id_required",
            )
        if automatic and self.patcher.snapshot_store is not None:
            snapshot = self.patcher.snapshot_store.get(pid)
            if snapshot is not None:
                targets = tuple(item for item in snapshot.paths if not path or item == path)
                record_automatic_patch_restore(self.project_context, "restore_patch", targets)
        try:
            result, reason = self.patcher.restore_patch_by_id(
                pid, path=path, hunk_index=hunk_index, hunk_fingerprint=str(hunk_fingerprint or "")
            )
        except (MutationPathChangedError, LinkTraversalError) as exc:
            return self._mutation_blocked("restore_patch", exc, patch_id=pid)
        if result is None:
            return ToolResult(
                "restore_patch",
                "blocked",
                f"Restore no disponible: {reason}",
                {"patch_id": pid, "reason": reason},
                blocked_reason=reason,
            )
        self.inventory.refresh(force=True)
        return ToolResult(
            "restore_patch",
            "ok",
            "Restore aplicado desde snapshot.",
            {"restored_paths": list(result.applied_paths), "patch_id": pid},
        )

    def _permission_decision(self, action: PermissionAction) -> PermissionDecision | None:
        scope = self.filesystem_scope_resolver.conversation_scope
        if scope is None:
            return None
        return PermissionModePolicy(scope.permission_mode).decide(action)

    def repair_patch(self) -> ToolResult:
        return ToolResult(
            "repair_patch",
            "blocked",
            "El repair loop necesita el contexto del modelo y se orquesta desde MissionController/ResponseCycle.",
            blocked_reason="repair_requires_mission_context",
        )

    def verify_patch(self, paths: list[str] | tuple[str, ...]) -> ToolResult:
        if self.verifier is None:
            return ToolResult(
                "verify_patch", "blocked", "Verifier no configurado.", blocked_reason="verifier_unavailable"
            )
        report = self.verifier.verify(applied_paths=tuple(paths))
        output = f"structural={report.structural.status}, semantic={report.semantic.status}"
        return ToolResult("verify_patch", "ok" if report.passed else "failed", output, _verification_artifact(report))
