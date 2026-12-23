"""Runtime inspection, summaries and tool results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


@dataclass(frozen=True)
class ToolResult:
    name: str
    status: str
    output: str = ""
    artifacts: dict[str, object] = field(default_factory=dict)
    requires_approval: bool = False
    blocked_reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class RuntimeViewTools:
    """Runtime inspection, summaries and tool results."""

    if TYPE_CHECKING:
        inventory: ProjectInventory
        project_context: ProjectContextManager

    def inspect_project(self) -> ToolResult:
        self.inventory.refresh()
        return ToolResult("inspect_project", "ok", self.inventory.project_summary_text())

    def refresh_inventory(self) -> ToolResult:
        snapshot = self.inventory.refresh(force=True)
        return ToolResult("refresh_inventory", "ok", "Inventario actualizado.", {"files": len(snapshot.files)})

    def summarize_project(self) -> ToolResult:
        return ToolResult("summarize_project", "ok", self.project_context.build_project_overview())

    def detect_project_type(self) -> ToolResult:
        root = self.project_context.profile.root_path
        markers: dict[str, object] = {
            "python": (root / "pyproject.toml").exists() or (root / "requirements.txt").exists(),
            "node": (root / "package.json").exists(),
            "tests": (root / "tests").exists(),
        }
        detected = ", ".join(name for name, enabled in markers.items() if enabled) or "desconocido"
        return ToolResult("detect_project_type", "ok", detected, markers)

    def summarize_changes(self, paths: list[str] | tuple[str, ...]) -> ToolResult:
        return ToolResult(
            "summarize_changes", "ok", "Archivos modificados: " + ", ".join(paths), {"paths": list(paths)}
        )

    def summarize_validation(self, command: str = "", returncode: int = 0) -> ToolResult:
        status = "PASS" if returncode == 0 else "FAIL"
        return ToolResult(
            "summarize_validation",
            "ok" if returncode == 0 else "failed",
            f"{status}: {command}",
            {"returncode": returncode},
        )

    def final_report(self, summary: str, status: str = "completed") -> ToolResult:
        return ToolResult("final_report", "ok", summary, {"status": status})
