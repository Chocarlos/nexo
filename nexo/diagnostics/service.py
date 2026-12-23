from __future__ import annotations

from pathlib import Path

from nexo.diagnostics.models import (
    DiagnosticsReport,
    LspDiagnosticsSummary,
    PatchesDiagnostics,
    SecurityDiagnostics,
    TestsDiagnostics,
    ValidationDiagnostics,
    WorkspaceDiagnostics,
)
from nexo.execution_isolation import known_isolation
from nexo.lsp.manager import LspManager
from nexo.patch_record import PatchRecordStore
from nexo.telemetry import TechnicalTelemetry


class DiagnosticsService:
    """Single source of truth for runtime health.

    Reuses Phase 1 stores/contracts (PatchRecordStore, validation artifacts,
    test classification) and the new LSP layer. Every section degrades
    independently: a missing source becomes an empty/unavailable section,
    never an exception, and never leaks secrets.
    """

    def __init__(
        self,
        *,
        project_root: Path,
        lsp_manager: LspManager | None = None,
        patch_record_store: PatchRecordStore | None = None,
        runtime=None,
        telemetry: TechnicalTelemetry | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        # Informe #25 1.2: cuando hay runtime, el LSP hereda el perfil de
        # riesgo/aislamiento del runner para no correr pyright en host en un
        # repo untrusted sin aislamiento real.
        _runner = getattr(getattr(runtime, "action_executor", None), "shell_runner", None)
        self.lsp_manager = lsp_manager or LspManager(
            self.project_root,
            risk_policy=getattr(_runner, "risk_policy", None),
            isolation=known_isolation(_runner),
        )
        self.patch_record_store = patch_record_store
        self.runtime = runtime
        self.telemetry = telemetry or TechnicalTelemetry(self.project_root)

    def build(self, *, run_lsp: bool = False) -> DiagnosticsReport:
        report = DiagnosticsReport(
            workspace=self._workspace(),
            lsp=self._lsp(run_lsp=run_lsp),
            tests=self._tests(),
            validation=self._validation(),
            patches=self._patches(),
            security=self._security(),
        )
        self.telemetry.record(
            "diagnostics_built",
            {
                "lsp_available": report.lsp.available,
                "lsp_count": report.lsp.diagnostics_count,
                "tests_available": report.tests.available,
                "tests_failed": report.tests.failed,
            },
        )
        return report

    # ------------------------------------------------------------------
    def _workspace(self) -> WorkspaceDiagnostics:
        stack = []
        if (self.project_root / "pyproject.toml").exists() or (self.project_root / "requirements.txt").exists():
            stack.append("python")
        if (self.project_root / "package.json").exists():
            stack.append("node")
        return WorkspaceDiagnostics(
            root=str(self.project_root),
            git_status_summary="git metadata not collected over diagnostics",
            detected_stack=", ".join(stack) or "unknown",
        )

    def _lsp(self, *, run_lsp: bool) -> LspDiagnosticsSummary:
        capability = self.lsp_manager.get_lsp_capabilities()
        if not capability.available:
            return LspDiagnosticsSummary(
                available=False,
                fallback_reason=capability.fallback_reason or "LSP no disponible",
            )
        if not run_lsp:
            return LspDiagnosticsSummary(
                available=True, fallback_reason="diagnostics LSP no ejecutados (run_lsp=false)"
            )
        result = self.lsp_manager.get_workspace_diagnostics()
        if not result.available:
            return LspDiagnosticsSummary(available=False, fallback_reason=result.fallback_reason)
        by_file: dict[str, int] = {}
        for diag in result.payload:
            by_file[diag.path] = by_file.get(diag.path, 0) + 1
        return LspDiagnosticsSummary(
            available=True,
            diagnostics_count=len(result.payload),
            diagnostics_by_file=by_file,
        )

    def _latest_job(self):
        if self.runtime is None:
            return None
        try:
            jobs = self.runtime.list_jobs()
        except Exception:
            return None
        if not jobs:
            return None
        return sorted(jobs, key=lambda j: getattr(j, "updated_at", "") or "")[-1]

    def _tests(self) -> TestsDiagnostics:
        job = self._latest_job()
        if job is None:
            return TestsDiagnostics(available=False)
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        classification = artifacts.get("test_failure_classification")
        if not isinstance(classification, dict):
            return TestsDiagnostics(available=False, last_run=getattr(job, "updated_at", ""))
        return TestsDiagnostics(
            available=True,
            last_run=getattr(job, "updated_at", ""),
            passed=int(classification.get("passed", 0) or 0),
            failed=len(classification.get("introduced", []) or []) + len(classification.get("preexisting", []) or []),
            preexisting_failures=tuple(str(x) for x in classification.get("preexisting", []) or []),
            introduced_failures=tuple(str(x) for x in classification.get("introduced", []) or []),
        )

    def _validation(self) -> ValidationDiagnostics:
        job = self._latest_job()
        if job is None:
            return ValidationDiagnostics()
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        payload = artifacts.get("validation_level")
        if not isinstance(payload, dict):
            return ValidationDiagnostics(latest_mission_id=job.job_id)
        return ValidationDiagnostics(
            latest_mission_id=job.job_id,
            required_level=payload.get("required_level"),
            passed=payload.get("satisfied"),
            blockers=tuple(str(x) for x in payload.get("missing", []) or []),
        )

    def _patches(self) -> PatchesDiagnostics:
        if self.patch_record_store is None:
            return PatchesDiagnostics()
        try:
            records = self.patch_record_store.list_all()
        except Exception:
            return PatchesDiagnostics()
        recent = records[-10:]
        rolled = sum(1 for r in records if r.rollback_status == "rolled_back")
        return PatchesDiagnostics(
            recent_patch_records=tuple(
                {
                    "patch_id": r.patch_id,
                    "mission_id": r.mission_id,
                    "risk_class": r.risk_class,
                    "validation_result": r.validation_result,
                    "rollback_status": r.rollback_status,
                }
                for r in recent
            ),
            rolled_back_count=rolled,
        )

    def _security(self) -> SecurityDiagnostics:
        profile = "default"
        pending = 0
        if self.runtime is not None:
            try:
                pending = len(self.runtime.pending_approvals())
            except Exception:
                pending = 0
            patcher = getattr(getattr(self.runtime, "action_executor", None), "patcher", None)
            risk_policy = getattr(patcher, "risk_policy", None)
            if risk_policy is not None:
                profile = getattr(risk_policy, "risk_profile", "") or "default"
        return SecurityDiagnostics(
            policy_profile=profile,
            pending_approvals=pending,
            sensitive_findings_redacted=True,
        )
