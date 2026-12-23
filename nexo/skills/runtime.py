from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nexo.skills.loader import SkillRecord

LOGGER = logging.getLogger(__name__)
ENFORCEMENT_ENV = "NEXO_SKILL_TOOL_ENFORCEMENT"


@dataclass(frozen=True)
class SkillRuntimeResult:
    skill_id: str
    status: str
    instructions: str = ""
    tool_names: tuple[str, ...] = ()
    blocked_tools: tuple[str, ...] = ()
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ready"

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "status": self.status,
            "instructions": self.instructions,
            "tool_names": list(self.tool_names),
            "blocked_tools": list(self.blocked_tools),
            "reason": self.reason,
        }


class SkillRuntime:
    """Prepares a skill invocation without bypassing the tool registry.

    Actual tool execution remains owned by ``AgentToolRegistry.execute`` so its
    approval, redaction and evidence backstops remain authoritative.
    """

    def audit_tool_use(self, skill_id: str, declared_tools: tuple[str, ...], tool_name: str, job_id: str) -> None:
        """Record a declared-tool mismatch without blocking the action."""
        mode = os.environ.get(ENFORCEMENT_ENV, "audit").strip().lower()
        if mode == "off" or not declared_tools or tool_name in declared_tools:
            return
        # Declarative Skill constraints are diagnostic, so keep them out of the
        # warning channel used for actionable runtime failures.
        LOGGER.info(
            "skill_tool_violation",
            extra={"event": "skill_tool_violation", "skill": skill_id, "tool": tool_name, "job": job_id},
        )

    def prepare(self, record: SkillRecord, tool_registry: Any, *, mode: str = "ANY") -> SkillRuntimeResult:
        manifest = record.manifest
        if "ANY" not in manifest.allowed_modes and mode.upper() not in {
            item.upper() for item in manifest.allowed_modes
        }:
            return SkillRuntimeResult(
                skill_id=manifest.skill_id,
                status="blocked",
                reason="modo no permitido por la Skill",
            )
        available: list[str] = []
        blocked: list[str] = []
        for tool_name in manifest.tools:
            try:
                spec = tool_registry.get(tool_name)
            except (KeyError, AttributeError):
                blocked.append(tool_name)
            else:
                expected_scope = (manifest.tool_scopes or {}).get(tool_name, "read")
                actual_scope = self._tool_scope(spec)
                if actual_scope != expected_scope:
                    blocked.append(tool_name)
                else:
                    available.append(tool_name)
        if blocked:
            return SkillRuntimeResult(
                skill_id=manifest.skill_id,
                status="blocked",
                instructions=record.instructions_text,
                tool_names=tuple(available),
                blocked_tools=tuple(blocked),
                reason="la Skill declara tools no disponibles",
            )
        return SkillRuntimeResult(
            skill_id=manifest.skill_id,
            status="ready",
            instructions=record.instructions_text,
            tool_names=tuple(available),
        )

    def execute(
        self,
        record: SkillRecord,
        tool_registry: Any,
        tool_name: str,
        *,
        mode: str = "ANY",
        arguments: Mapping[str, object] | None = None,
        **kwargs: object,
    ) -> Any:
        """Execute only a declared tool through the authoritative registry.

        The source is marked as ``subagent`` so the registry's external-surface
        approval backstop remains active for side-effecting tools.
        """

        prepared = self.prepare(record, tool_registry, mode=mode)
        if not prepared.ok or tool_name not in prepared.tool_names:
            return {
                "name": tool_name,
                "status": "blocked",
                "blocked_reason": prepared.reason or "tool_no_declarada_por_la_Skill",
                "requires_approval": False,
            }
        payload = {**dict(arguments or {}), **kwargs}
        return tool_registry.execute(tool_name, _source="subagent", **payload)

    @staticmethod
    def _tool_scope(spec: Any) -> str:
        risk = str(getattr(spec, "risk_class", "") or "").upper()
        if "NETWORK" in risk or "WEB" in risk:
            return "network"
        if bool(getattr(spec, "side_effects", False)) or any(
            marker in risk for marker in ("WRITE", "DELETE", "SHELL", "SANDBOX")
        ):
            return "write"
        return "read"
