from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

from scripts.check_architecture import ALLOWED_CYCLES, LOC_CEILINGS, LOC_EXEMPTIONS, check_cycles, check_loc
from scripts.check_critical_coverage import (
    _TOOL_MODULES,
    CRITICAL_THRESHOLDS,
    CoverageResult,
    evaluate_report,
)
from scripts.check_pyright_baseline import DiagnosticKey, compare_diagnostics, diagnostics_from_report


def test_pyright_baseline_detects_new_diagnostic() -> None:
    known = DiagnosticKey("chatbot/a.py", "reportArgumentType", "known")
    new = DiagnosticKey("chatbot/b.py", "reportReturnType", "new")

    baseline = Counter({known: 1})
    actual = Counter({known: 1, new: 1})

    new_diagnostics, resolved_diagnostics = compare_diagnostics(baseline=baseline, actual=actual)

    assert new_diagnostics == Counter({new: 1})
    assert resolved_diagnostics == Counter()


def test_pyright_report_normalizes_diagnostic_keys() -> None:
    report = {
        "generalDiagnostics": [
            {
                "file": "file:///C:/outside/project/chatbot/a.py",
                "rule": "reportArgumentType",
                "message": "first line\nsecond line",
            }
        ]
    }

    diagnostics = diagnostics_from_report(report)

    assert diagnostics == Counter(
        {DiagnosticKey("C:/outside/project/chatbot/a.py", "reportArgumentType", "first line"): 1}
    )


def test_pyright_ignores_optional_dependency_import_noise() -> None:
    # El gate debe ser determinista con o sin extras instalados: un
    # reportMissingImports sobre una dep opcional (sentence_transformers, keyring...)
    # no cuenta como diagnostico, pero un error de tipo real en el mismo fichero si.
    report = {
        "generalDiagnostics": [
            {
                "file": "file:///repo/chatbot/embeddings.py",
                "rule": "reportMissingImports",
                "message": 'Import "sentence_transformers" could not be resolved',
            },
            {
                "file": "file:///repo/chatbot/credentials.py",
                "rule": "reportMissingImports",
                "message": 'Import "keyring" could not be resolved',
            },
            {
                "file": "file:///repo/chatbot/embeddings.py",
                "rule": "reportArgumentType",
                "message": "error de tipo real",
            },
        ]
    }

    diagnostics = diagnostics_from_report(report)

    assert all(key.rule != "reportMissingImports" for key in diagnostics)
    assert any(key.rule == "reportArgumentType" for key in diagnostics)


def _coverage_report(*, statements: float, branches: float) -> dict[str, object]:
    files = {}
    for path, (statements_min, branches_min) in CRITICAL_THRESHOLDS.items():
        files[path] = {
            "summary": {
                "percent_statements_covered": max(statements, statements_min),
                "percent_branches_covered": max(branches, branches_min),
            }
        }
    tool_stmt_min, tool_branch_min = CRITICAL_THRESHOLDS["nexo/tools.py"]
    tool_stmt = max(statements, tool_stmt_min)
    tool_branch = max(branches, tool_branch_min)
    for tool_path in _TOOL_MODULES:
        files[tool_path] = {
            "summary": {
                "percent_statements_covered": tool_stmt,
                "percent_branches_covered": tool_branch,
                "num_statements": 1000,
                "covered_lines": int(round(tool_stmt * 10)),
                "num_branches": 1000,
                "covered_branches": int(round(tool_branch * 10)),
            }
        }
    return {
        "totals": {
            "percent_statements_covered": statements,
            "percent_branches_covered": branches,
        },
        "files": files,
    }


def test_critical_coverage_accepts_measured_baseline() -> None:
    global_result, critical_results = evaluate_report(_coverage_report(statements=91.0, branches=81.0))

    assert global_result.passed
    assert all(result.passed for result in critical_results)


def test_critical_coverage_rejects_global_branch_regression() -> None:
    global_result, critical_results = evaluate_report(_coverage_report(statements=91.0, branches=79.9))

    assert not global_result.passed
    assert all(result.passed for result in critical_results)


def test_critical_coverage_rejects_module_regression() -> None:
    report = _coverage_report(statements=91.0, branches=81.0)
    files = report["files"]
    assert isinstance(files, dict)
    files["nexo/patcher.py"] = {
        "summary": {
            "percent_statements_covered": 86.9,
            "percent_branches_covered": 71.0,
        }
    }

    _, critical_results = evaluate_report(report)
    by_path = {result.path: result for result in critical_results}

    assert isinstance(by_path["nexo/patcher.py"], CoverageResult)
    assert not by_path["nexo/patcher.py"].passed


def test_architecture_gate_has_non_empty_ratchet() -> None:
    assert ALLOWED_CYCLES == ()
    assert LOC_EXEMPTIONS == {}
    assert LOC_CEILINGS
    assert "nexo/runtime/execution.py" in LOC_CEILINGS


def test_python_sources_do_not_import_legacy_package() -> None:
    import re

    root = Path(__file__).resolve().parents[1]
    legacy_import = re.compile(r"\b(?:from|import)\s+chatbot(?:[.\s]|$)")
    offenders = []
    for directory in ("nexo", "tests", "scripts", "benchmarks", "extras"):
        for path in (root / directory).rglob("*.py"):
            if legacy_import.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(root).as_posix())
    assert offenders == []


def test_architecture_gate_accepts_current_baseline() -> None:
    cycle_errors, _ = check_cycles()
    loc_errors, _ = check_loc()

    assert cycle_errors == []
    assert loc_errors == []


def test_runtime_has_no_silent_broad_exception_handlers() -> None:
    root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []
    for path in (root / "nexo").rglob("*.py"):
        if "bridge" in path.relative_to(root / "nexo").parts:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            # `except:` desnudo y tuplas que incluyen Exception/BaseException
            # son igual de amplios que `except Exception`.
            caught = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
            if node.type is not None and not any(
                ast.unparse(item) in {"Exception", "BaseException"} for item in caught if item is not None
            ):
                continue
            terminal = all(
                isinstance(statement, (ast.Pass, ast.Continue))
                or isinstance(statement, ast.Return)
                and statement.value is None
                for statement in node.body
            )
            if (
                terminal
                and not any(
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr in {"debug", "info", "warning", "error", "exception"}
                    for statement in node.body
                    for child in ast.walk(statement)
                )
                and "noqa: BLE001" not in source.splitlines()[node.lineno - 1]
            ):
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")

    assert offenders == []


def test_ci_full_gate_has_ubuntu_pyright_canary() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")

    assert "ubuntu-latest" in workflow
    assert "python scripts/test_phases.py full" in workflow
    assert "check_pyright_baseline.py" in (root / "scripts" / "test_phases.py").read_text(encoding="utf-8")


def test_loopback_tests_use_kernel_assigned_ports_directly() -> None:
    root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []
    for path in (root / "tests").glob("test_*.py"):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if "_free_port" in text or 'bind(("127.0.0.1", 0))' in text:
            offenders.append(path.name)

    assert offenders == []
