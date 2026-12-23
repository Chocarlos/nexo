from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / ".test_tmp" / "coverage.json"

GLOBAL_STATEMENTS_MIN = 90.0
GLOBAL_BRANCHES_MIN = 80.0

CRITICAL_THRESHOLDS: dict[str, tuple[float, float]] = {
    "nexo/agent_actions.py": (96.0, 92.0),
    "nexo/tools.py": (98.0, 97.0),
    "nexo/http_handlers/payloads.py": (85.0, 70.0),
    "nexo/input_validation.py": (100.0, 100.0),
    "nexo/mcp_adapter.py": (91.0, 90.0),
    "nexo/mcp_server.py": (77.0, 72.0),
    "nexo/patcher.py": (87.0, 71.0),
    "nexo/risk_policy.py": (96.0, 89.0),
    # T1/T6 (2026-07-03): los modulos runtime/seguridad que deciden cierre,
    # evidencia, credenciales y sandbox entran al gate con floors ~2 puntos
    # bajo lo medido; los floors con slack historico (lifecycle 66, approvals
    # 78) se aprietan hacia los valores reales para que el decaimiento
    # silencioso dispare el gate.
    "nexo/credentials.py": (85.0, 77.0),  # real 87.6/79.8
    "nexo/execution_isolation.py": (90.0, 85.0),  # real 82.4/64.8 -> matriz T4 lo sube
    "nexo/intent_classifier.py": (96.0, 92.0),  # real 98.4/95.2
    "nexo/mission_verification.py": (97.0, 94.0),  # real 99.5/97.6
    "nexo/objective_evaluator.py": (84.0, 75.0),  # real 86.6/77.3
    "nexo/runtime/approvals.py": (92.0, 82.0),  # NEXO-AUDIT-018 + T6: real 94.5/85.5
    "nexo/runtime/execution.py": (85.0, 77.0),  # real 87.5/79.8
    "nexo/runtime/lifecycle.py": (84.0, 72.0),  # T6: real 87.1/75.5
    "nexo/runtime/storage.py": (82.0, 70.0),
    "nexo/tool_evidence.py": (91.0, 82.0),  # real 93.3/84.1
    "nexo/validator.py": (83.0, 78.0),  # NEXO-AUDIT-018: incluido en critical coverage (real 83.6/78.8)
    "nexo/lsp/diagnostics.py": (89.0, 78.0),
    "nexo/shell_runner.py": (91.0, 80.0),
    "nexo/test_strategy.py": (99.0, 95.0),
    "nexo/egress_policy.py": (90.0, 80.0),
    "nexo/hook_integrity.py": (90.0, 80.0),
    "nexo/hooks.py": (90.0, 80.0),
    "nexo/runtime/execution_budget.py": (90.0, 80.0),
    "nexo/subagent_acceptance.py": (90.0, 80.0),
    "nexo/subagent_orchestration.py": (90.0, 80.0),
    "nexo/subagent_staging.py": (90.0, 80.0),
    "nexo/conversation_bus.py": (90.0, 80.0),
}


# Preserve the original tools floor across the facade and the extracted code.
_TOOL_MODULES = (
    "nexo/tools.py",
    "nexo/tools_read_search.py",
    "nexo/tools_write_patch.py",
    "nexo/tools_runtime_views.py",
)


@dataclass(frozen=True)
class CoverageResult:
    path: str
    statements: float
    branches: float
    statements_min: float
    branches_min: float

    @property
    def passed(self) -> bool:
        return self.statements >= self.statements_min and self.branches >= self.branches_min


def _coverage_percent(summary: dict[str, object], key: str) -> float:
    raw = summary.get(key)
    if not isinstance(raw, (int, float)):
        raise ValueError(f"coverage summary no contiene {key} numerico")
    return float(raw)


def _file_summary(files: dict[str, object], path: str) -> dict[str, object]:
    payload = files.get(path)
    if not isinstance(payload, dict) or not isinstance(summary := payload.get("summary"), dict):
        raise ValueError(f"coverage JSON no contiene summary para {path}")
    return summary


def _tools_coverage(files: dict[str, object]) -> tuple[float, float]:
    summaries = [_file_summary(files, path) for path in _TOOL_MODULES]
    statements = sum(_coverage_percent(summary, "num_statements") for summary in summaries)
    covered_lines = sum(_coverage_percent(summary, "covered_lines") for summary in summaries)
    branches = sum(_coverage_percent(summary, "num_branches") for summary in summaries)
    covered_branches = sum(_coverage_percent(summary, "covered_branches") for summary in summaries)
    return (
        100 * covered_lines / statements if statements else 100,
        100 * covered_branches / branches if branches else 100,
    )


def evaluate_report(report: dict[str, object]) -> tuple[CoverageResult, list[CoverageResult]]:
    totals = report.get("totals")
    files = report.get("files")
    if not isinstance(totals, dict) or not isinstance(files, dict):
        raise ValueError("coverage JSON debe contener totals y files")

    global_result = CoverageResult(
        path="TOTAL",
        statements=_coverage_percent(totals, "percent_statements_covered"),
        branches=_coverage_percent(totals, "percent_branches_covered"),
        statements_min=GLOBAL_STATEMENTS_MIN,
        branches_min=GLOBAL_BRANCHES_MIN,
    )

    normalized_files = {str(path).replace("\\", "/"): payload for path, payload in files.items()}
    critical_results: list[CoverageResult] = []
    for path, (statements_min, branches_min) in CRITICAL_THRESHOLDS.items():
        if path == "nexo/tools.py":
            statements, branches = _tools_coverage(normalized_files)
        else:
            summary = _file_summary(normalized_files, path)
            statements = _coverage_percent(summary, "percent_statements_covered")
            branches = _coverage_percent(summary, "percent_branches_covered")
        critical_results.append(
            CoverageResult(
                path=path,
                statements=statements,
                branches=branches,
                statements_min=statements_min,
                branches_min=branches_min,
            )
        )
    return global_result, critical_results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate de cobertura global y modulos criticos.")
    parser.add_argument("report", nargs="?", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args(argv)

    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError("coverage JSON debe ser objeto")
        global_result, critical_results = evaluate_report(report)
    except Exception as exc:
        print(f"[FAIL] critical coverage gate: {exc}")
        return 2

    all_results = [global_result, *critical_results]
    failed = [result for result in all_results if not result.passed]
    for result in all_results:
        status = "PASS" if result.passed else "FAIL"
        print(
            f"[{status}] {result.path}: statements {result.statements:.2f}% >= {result.statements_min:.2f}%, "
            f"branches {result.branches:.2f}% >= {result.branches_min:.2f}%"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
