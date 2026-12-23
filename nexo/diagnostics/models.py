from __future__ import annotations

from dataclasses import dataclass, field

from nexo.redaction import redact_sensitive_text


@dataclass(frozen=True)
class WorkspaceDiagnostics:
    root: str
    git_status_summary: str = ""
    detected_stack: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "git_status_summary": redact_sensitive_text(self.git_status_summary, 600),
            "detected_stack": self.detected_stack,
        }


@dataclass(frozen=True)
class LspDiagnosticsSummary:
    available: bool
    diagnostics_count: int = 0
    diagnostics_by_file: dict[str, int] = field(default_factory=dict)
    fallback_reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "diagnostics_count": self.diagnostics_count,
            "diagnostics_by_file": dict(self.diagnostics_by_file),
            "fallback_reason": self.fallback_reason,
        }


@dataclass(frozen=True)
class TestsDiagnostics:
    last_run: str = ""
    passed: int = 0
    failed: int = 0
    preexisting_failures: tuple[str, ...] = ()
    introduced_failures: tuple[str, ...] = ()
    available: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "last_run": self.last_run,
            "passed": self.passed,
            "failed": self.failed,
            "preexisting_failures": list(self.preexisting_failures),
            "introduced_failures": list(self.introduced_failures),
        }


@dataclass(frozen=True)
class ValidationDiagnostics:
    latest_mission_id: str = ""
    required_level: int | None = None
    passed: bool | None = None
    blockers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "latest_mission_id": self.latest_mission_id,
            "required_level": self.required_level,
            "passed": self.passed,
            "blockers": list(self.blockers),
        }


@dataclass(frozen=True)
class PatchesDiagnostics:
    recent_patch_records: tuple[dict[str, object], ...] = ()
    rolled_back_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "recent_patch_records": list(self.recent_patch_records),
            "rolled_back_count": self.rolled_back_count,
        }


@dataclass(frozen=True)
class SecurityDiagnostics:
    policy_profile: str = "default"
    pending_approvals: int = 0
    sensitive_findings_redacted: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "policy_profile": self.policy_profile,
            "pending_approvals": self.pending_approvals,
            "sensitive_findings_redacted": self.sensitive_findings_redacted,
        }


@dataclass(frozen=True)
class DiagnosticsReport:
    workspace: WorkspaceDiagnostics
    lsp: LspDiagnosticsSummary
    tests: TestsDiagnostics
    validation: ValidationDiagnostics
    patches: PatchesDiagnostics
    security: SecurityDiagnostics

    def to_dict(self) -> dict[str, object]:
        return {
            "workspace": self.workspace.to_dict(),
            "lsp": self.lsp.to_dict(),
            "tests": self.tests.to_dict(),
            "validation": self.validation.to_dict(),
            "patches": self.patches.to_dict(),
            "security": self.security.to_dict(),
        }
