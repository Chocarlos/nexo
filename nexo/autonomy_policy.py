from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from nexo.risk_policy import ProjectRiskPolicy


class AutonomyProfile(str, Enum):
    MANUAL = "manual"
    ASSISTED = "assisted"
    SAFE_AUTO = "safe_auto"
    FULL_AUTO_DEV = "full_auto_dev"
    CI_AGENT = "ci_agent"


class PermissionDecision(str, Enum):
    AUTO_APPROVE = "auto_approve"
    CONFIRM = "confirm"
    CONFIRM_STRICT = "confirm_strict"
    BLOCK = "block"


@dataclass(frozen=True)
class ActionPermission:
    action_type: str
    decision: str
    reason: str
    risk_class: str = ""
    confirmation_token: str = ""

    @property
    def requires_confirmation(self) -> bool:
        return self.decision in {PermissionDecision.CONFIRM.value, PermissionDecision.CONFIRM_STRICT.value}

    @property
    def blocked(self) -> bool:
        return self.decision == PermissionDecision.BLOCK.value

    def to_dict(self) -> dict[str, str]:
        return {
            "action_type": self.action_type,
            "decision": self.decision,
            "reason": self.reason,
            "risk_class": self.risk_class,
            "confirmation_token": self.confirmation_token,
        }


READ_ACTIONS = {"read_file", "list_dir", "search_repo", "inspect_inventory", "retrieve_context"}
TEST_ACTIONS = {"run_tests"}
PATCH_PREVIEW_ACTIONS = {"propose_patch"}
WRITE_ACTIONS = {"apply_patch", "write_source_file", "write_config_file"}
STRICT_ACTIONS = {
    "write_sensitive_file",
    "delete_file",
    "move_or_rename_file",
    "install_dependency",
    "network_access",
    "git_write",
    "git_commit",
    "git_push",
}
BLOCKED_ACTIONS = {"destructive_shell", "unsafe_shell"}


class AutonomyPolicy:
    def __init__(self, profile: str = AutonomyProfile.SAFE_AUTO.value) -> None:
        self.profile = self._normalize_profile(profile)

    def decide(self, action_type: str, *, paths: tuple[str, ...] = (), risk_class: str = "") -> ActionPermission:
        normalized_action = str(action_type).strip()
        normalized_risk = str(risk_class or "").strip().upper()
        sensitive = next((path for path in paths if ProjectRiskPolicy.is_sensitive_path(path)), "")
        if sensitive:
            return ActionPermission(
                normalized_action,
                PermissionDecision.CONFIRM_STRICT.value,
                "archivo sensible requiere confirmacion estricta",
                normalized_risk,
                sensitive,
            )
        if normalized_action in BLOCKED_ACTIONS or normalized_risk in {"SHELL_UNSAFE", "FILE_DELETE"}:
            return ActionPermission(
                normalized_action, PermissionDecision.BLOCK.value, "accion destructiva o insegura", normalized_risk
            )
        if self.profile == AutonomyProfile.MANUAL.value:
            if normalized_action in READ_ACTIONS:
                return ActionPermission(
                    normalized_action, PermissionDecision.AUTO_APPROVE.value, "lectura local segura", normalized_risk
                )
            return ActionPermission(
                normalized_action,
                PermissionDecision.CONFIRM.value,
                "perfil manual requiere aprobacion",
                normalized_risk,
            )
        if normalized_action in READ_ACTIONS or normalized_action in TEST_ACTIONS:
            return ActionPermission(
                normalized_action, PermissionDecision.AUTO_APPROVE.value, "accion local deterministica", normalized_risk
            )
        if normalized_action in PATCH_PREVIEW_ACTIONS:
            return ActionPermission(
                normalized_action,
                PermissionDecision.AUTO_APPROVE.value,
                "patch preview no escribe en disco",
                normalized_risk,
            )
        if normalized_action in WRITE_ACTIONS:
            if self.profile in {AutonomyProfile.FULL_AUTO_DEV.value, AutonomyProfile.CI_AGENT.value}:
                return ActionPermission(
                    normalized_action,
                    PermissionDecision.CONFIRM.value,
                    "escritura requiere confirmacion normal",
                    normalized_risk,
                )
            return ActionPermission(
                normalized_action,
                PermissionDecision.CONFIRM.value,
                "safe_auto no escribe sin aprobacion",
                normalized_risk,
            )
        if normalized_action in STRICT_ACTIONS:
            return ActionPermission(
                normalized_action,
                PermissionDecision.CONFIRM_STRICT.value,
                "accion sensible requiere confirmacion estricta",
                normalized_risk,
                normalized_action,
            )
        return ActionPermission(
            normalized_action, PermissionDecision.CONFIRM.value, "accion ambigua requiere aprobacion", normalized_risk
        )

    @staticmethod
    def _normalize_profile(profile: str) -> str:
        normalized = str(profile or AutonomyProfile.SAFE_AUTO.value).strip().lower()
        if normalized == "high_auto":
            return AutonomyProfile.FULL_AUTO_DEV.value
        if normalized not in {item.value for item in AutonomyProfile}:
            return AutonomyProfile.SAFE_AUTO.value
        return normalized
