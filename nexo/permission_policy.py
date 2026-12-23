from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from nexo.conversation_scope import ConversationScope, PermissionMode

AUTOMATIC_MODE_WARNING = (
    "Automatico permite a Nexo leer, modificar, ejecutar, transmitir y eliminar cualquier recurso que permita "
    "el sistema operativo, sin aprobaciones ni sandbox interno. Puede causar borrado irreversible, dano al "
    "sistema, exposicion de credenciales y envio de informacion a servicios externos."
)
AUTOMATIC_CRITICAL_MUTATION = "automatic_critical_mutation"
HOOK_GOVERNANCE_REQUIRES_HUMAN = "hook_governance_requires_human"
_CRITICAL_DIRECTORIES = frozenset({(".git", "hooks"), (".git", "info"), (".github", "workflows")})
_HOOK_GOVERNANCE_FILENAMES = frozenset(
    {"hooks_registry.json", "hooks_registry.lock", "hooks_outcomes.json", "hooks_outcomes.json.lock"}
)


def is_critical_mutation_path(path: str) -> bool:
    """Identify the Git and workflow families governed by the mutation policy."""
    parts = PurePosixPath(path.replace("\\", "/").casefold()).parts
    return parts[-2:] == (".git", "config") or any(
        (parent, child) in _CRITICAL_DIRECTORIES for parent, child in zip(parts, parts[1:], strict=False)
    )


def is_hook_governance_path(path: str) -> bool:
    """Identify governed local state that requires human confirm_strict."""
    parts = PurePosixPath(path.replace("\\", "/").casefold()).parts
    if not parts:
        return False
    if parts[-1] in _HOOK_GOVERNANCE_FILENAMES or "mcp_descriptor_pins" in parts:
        return True
    return any((parent, child) == (".nexo", "hooks") for parent, child in zip(parts, parts[1:], strict=False))


class PermissionDisposition(str, Enum):
    ALLOW = "allow"
    APPROVE = "approve"
    APPROVE_STRICT = "approve_strict"


class PermissionOperation(str, Enum):
    READ = "read"
    MUTATE = "mutate"
    MOVE = "move"
    DELETE = "delete"
    EXECUTE = "execute"
    CLOUD_EGRESS = "cloud_egress"


_FILE_OPERATIONS = frozenset({PermissionOperation.MUTATE, PermissionOperation.MOVE, PermissionOperation.DELETE})


@dataclass(frozen=True)
class PermissionAction:
    action_kind: str
    operation: PermissionOperation
    external: bool = False
    overwrite: bool = False
    sensitive: bool = False
    human_only: bool = False

    @classmethod
    def read(cls, action_kind: str) -> PermissionAction:
        return cls(action_kind=action_kind, operation=PermissionOperation.READ)

    @classmethod
    def mutate(
        cls,
        action_kind: str,
        *,
        external: bool,
        overwrite: bool = False,
    ) -> PermissionAction:
        return cls(
            action_kind=action_kind,
            operation=PermissionOperation.MUTATE,
            external=external,
            overwrite=overwrite,
        )

    @classmethod
    def move(
        cls,
        action_kind: str,
        *,
        external: bool,
        overwrite: bool = False,
    ) -> PermissionAction:
        return cls(
            action_kind=action_kind,
            operation=PermissionOperation.MOVE,
            external=external,
            overwrite=overwrite,
        )

    @classmethod
    def delete(cls, action_kind: str, *, external: bool) -> PermissionAction:
        return cls(action_kind=action_kind, operation=PermissionOperation.DELETE, external=external)

    @classmethod
    def execute(cls, action_kind: str) -> PermissionAction:
        return cls(action_kind=action_kind, operation=PermissionOperation.EXECUTE)

    @classmethod
    def cloud_egress(cls, action_kind: str, *, sensitive: bool) -> PermissionAction:
        return cls(
            action_kind=action_kind,
            operation=PermissionOperation.CLOUD_EGRESS,
            sensitive=sensitive,
        )


@dataclass(frozen=True)
class PermissionDecision:
    disposition: PermissionDisposition
    preview_required: bool = False
    bypass_internal_sandbox: bool = False
    reason: str = ""

    @property
    def requires_approval(self) -> bool:
        return self.disposition is not PermissionDisposition.ALLOW

    @property
    def strict(self) -> bool:
        return self.disposition is PermissionDisposition.APPROVE_STRICT


@dataclass(frozen=True)
class PermissionModeChange:
    scope: ConversationScope
    requires_warning_confirmation: bool
    warning: str = ""


class PermissionModePolicy:
    """Single permission matrix for runtime and every public integration."""

    def __init__(self, mode: PermissionMode | str) -> None:
        self.mode = PermissionMode.parse(mode)

    def decide(self, action: PermissionAction) -> PermissionDecision:
        if action.human_only:
            return PermissionDecision(
                PermissionDisposition.APPROVE_STRICT,
                preview_required=True,
                bypass_internal_sandbox=False,
                reason=HOOK_GOVERNANCE_REQUIRES_HUMAN,
            )
        critical = action.sensitive and action.operation in _FILE_OPERATIONS
        if self.mode is PermissionMode.AUTOMATIC:
            return PermissionDecision(
                PermissionDisposition.ALLOW,
                bypass_internal_sandbox=True,
                reason=AUTOMATIC_CRITICAL_MUTATION if critical else "automatic_bypass",
            )
        if action.operation is PermissionOperation.READ:
            return PermissionDecision(PermissionDisposition.ALLOW, reason="read_only")
        if critical:
            return PermissionDecision(
                PermissionDisposition.APPROVE_STRICT,
                preview_required=True,
                reason="critical_mutation_requires_human",
            )
        if action.operation is PermissionOperation.DELETE or action.overwrite:
            return PermissionDecision(
                PermissionDisposition.APPROVE_STRICT,
                preview_required=True,
                reason="destructive_or_overwrite",
            )
        if action.operation is PermissionOperation.EXECUTE:
            return PermissionDecision(
                PermissionDisposition.APPROVE,
                preview_required=True,
                reason="command_preview_required",
            )
        if action.operation is PermissionOperation.CLOUD_EGRESS:
            return PermissionDecision(
                PermissionDisposition.APPROVE,
                preview_required=True,
                reason="cloud_egress_preview_required",
            )
        if action.external:
            return PermissionDecision(
                PermissionDisposition.APPROVE_STRICT,
                preview_required=True,
                reason="external_mutation",
            )
        if self.mode is PermissionMode.ACCEPT_EDITS:
            return PermissionDecision(PermissionDisposition.ALLOW, reason="accept_edits_inside_active_directory")
        return PermissionDecision(
            PermissionDisposition.APPROVE,
            preview_required=True,
            reason="ask_mode_mutation",
        )

    @staticmethod
    def request_mode_change(
        scope: ConversationScope,
        mode: PermissionMode | str,
        *,
        warning_accepted: bool = False,
    ) -> PermissionModeChange:
        normalized = PermissionMode.parse(mode)
        if normalized is PermissionMode.AUTOMATIC and not scope.automatic_warning_accepted and not warning_accepted:
            return PermissionModeChange(
                scope=scope,
                requires_warning_confirmation=True,
                warning=AUTOMATIC_MODE_WARNING,
            )
        changed = scope.with_permission_mode(
            normalized,
            warning_accepted=(warning_accepted or scope.automatic_warning_accepted),
        )
        return PermissionModeChange(scope=changed, requires_warning_confirmation=False)
