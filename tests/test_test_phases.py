from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.test_strategy import (
    PHASE1_PINNED_MODULES,
    PHASE1_TEST_MODULES,
    PHASE2_TEST_DISCOVER_DIRS,
    PHASE2_TEST_MODULES,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_script(script_name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "scripts" / script_name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestPhaseDefinitions(unittest.TestCase):
    def test_phase1_modules_exist(self) -> None:
        for module in PHASE1_TEST_MODULES:
            path = ROOT / (module.replace(".", "/") + ".py")
            self.assertTrue(path.exists(), f"phase1 referencia un modulo inexistente: {module}")

    def test_phase2_modules_exist(self) -> None:
        for module in PHASE2_TEST_MODULES:
            path = ROOT / (module.replace(".", "/") + ".py")
            self.assertTrue(path.exists(), f"phase2 referencia un modulo inexistente: {module}")

    def test_phase2_discover_dirs_exist(self) -> None:
        for directory in PHASE2_TEST_DISCOVER_DIRS:
            self.assertTrue((ROOT / directory).is_dir(), directory)

    def test_phases_do_not_overlap(self) -> None:
        overlap = set(PHASE1_TEST_MODULES) & set(PHASE2_TEST_MODULES)
        self.assertEqual(overlap, set(), f"modulos duplicados entre fases: {overlap}")

    def test_phase1_covers_security_critical_modules(self) -> None:
        # The fast tier must always include redaction and credential coverage:
        # they guard against secret leakage regressions.
        for required in (
            "tests.test_redaction",
            "tests.test_credentials",
            "tests.test_keys_command",
            "tests.test_safety_monitor",
        ):
            self.assertIn(required, PHASE1_TEST_MODULES)
            self.assertIn(required, PHASE1_PINNED_MODULES)

    def test_phase1_covers_phase_runner_contract(self) -> None:
        self.assertIn("tests.test_test_phases", PHASE1_TEST_MODULES)
        self.assertIn("tests.test_test_phases", PHASE1_PINNED_MODULES)

    def test_phase2_covers_event_bus_and_model_http_contracts(self) -> None:
        for required in (
            "tests.test_event_bus",
            "tests.test_event_bus_extended",
            "tests.test_model_doctor_status",
        ):
            self.assertIn(required, PHASE2_TEST_MODULES)

    def test_pinned_modules_are_subset_of_phase1(self) -> None:
        for module in PHASE1_PINNED_MODULES:
            self.assertIn(module, PHASE1_TEST_MODULES)


class TestPhaseRunnerCli(unittest.TestCase):
    def test_list_mode_does_not_execute(self) -> None:
        module = _load_script("test_phases.py", "nexo_test_phases")
        self.assertEqual(module.main(["phase1", "--list"]), module.EXIT_OK)
        self.assertEqual(module.main(["phase2", "--list"]), module.EXIT_OK)
        self.assertEqual(module.main(["full", "--list"]), module.EXIT_OK)

    def test_full_gate_includes_static_pyright_architecture_coverage_build_and_whitespace(self) -> None:
        module = _load_script("test_phases.py", "nexo_test_phases_full_steps")
        calls: list[tuple[str, tuple[str, ...]]] = []

        def fake_run_step(name: str, argv: list[str]) -> tuple[str, int, float]:
            calls.append((name, tuple(argv)))
            return name, 0, 0.0

        module.clean_bytecode = lambda root: (0, 0)
        module._run_step = fake_run_step
        module._require_full_tools = lambda: None

        results = module._full()

        names = [name for name, _ in calls]
        self.assertEqual(len(results), 11)
        self.assertIn("type-check (mypy)", names)
        self.assertIn("type-check (pyright global baseline)", names)
        self.assertIn("architecture gate", names)
        self.assertIn("suite completa con branch coverage", names)
        self.assertIn("coverage json", names)
        self.assertIn("critical coverage gate", names)
        self.assertIn("package build (sdist/wheel)", names)
        self.assertIn("whitespace diff check", names)
        lint_call = dict(calls)["lint (ruff)"]
        self.assertTrue(any(part.endswith("lint.py") for part in lint_call))
        pyright_call = dict(calls)["type-check (pyright global baseline)"]
        architecture_call = dict(calls)["architecture gate"]
        coverage_gate_call = dict(calls)["critical coverage gate"]
        self.assertTrue(any("check_pyright_baseline.py" in part for part in pyright_call))
        self.assertTrue(any("check_architecture.py" in part for part in architecture_call))
        self.assertTrue(any("check_critical_coverage.py" in part for part in coverage_gate_call))

    def test_full_preflight_reports_missing_dev_tools_without_running(self) -> None:
        module = _load_script("test_phases.py", "nexo_test_phases_preflight")

        def fake_find_spec(name: str):
            return None if name == "ruff" else object()

        with patch.object(module.importlib.util, "find_spec", side_effect=fake_find_spec):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = module.main(["full", "--preflight"])

        self.assertEqual(exit_code, module.EXIT_ERROR)
        self.assertIn("ruff", output.getvalue())
        self.assertIn("pip install -e .[dev]", output.getvalue())


class TestEffectivePhases(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.module = _load_script("test_phases.py", "nexo_test_phases_cache")
        self.module._TIMINGS_FILE = Path(self._tmp.name) / ".test_timings.json"

    def test_without_cache_uses_static_definitions(self) -> None:
        phase1, phase2, rebalanced = self.module._effective_phases(False)
        self.assertEqual(phase1, PHASE1_TEST_MODULES)
        self.assertEqual(phase2, PHASE2_TEST_MODULES)
        self.assertFalse(rebalanced)

    def test_no_rebalance_flag_ignores_cache(self) -> None:
        self.module._TIMINGS_FILE.write_text(json.dumps({PHASE1_TEST_MODULES[-1]: 9999.0}), encoding="utf-8")
        phase1, phase2, rebalanced = self.module._effective_phases(True)
        self.assertEqual(phase1, PHASE1_TEST_MODULES)
        self.assertFalse(rebalanced)

    def test_cache_with_slow_module_rebalances(self) -> None:
        # Un modulo no pinneado con tiempo absurdo debe degradarse a phase2.
        movable = [module for module in PHASE1_TEST_MODULES if module not in PHASE1_PINNED_MODULES]
        self.assertTrue(movable, "se necesita al menos un modulo no pinneado para esta prueba")
        slow = movable[0]
        self.module._TIMINGS_FILE.write_text(json.dumps({slow: 9999.0}), encoding="utf-8")
        phase1, phase2, rebalanced = self.module._effective_phases(False)
        self.assertTrue(rebalanced)
        self.assertNotIn(slow, phase1)
        self.assertIn(slow, phase2)
        self.assertEqual(set(phase1) | set(phase2), set(PHASE1_TEST_MODULES) | set(PHASE2_TEST_MODULES))

    def test_corrupt_cache_degrades_to_static(self) -> None:
        self.module._TIMINGS_FILE.write_text("{not json", encoding="utf-8")
        phase1, _, rebalanced = self.module._effective_phases(False)
        self.assertEqual(phase1, PHASE1_TEST_MODULES)
        self.assertFalse(rebalanced)

    def test_merge_timings_accumulates(self) -> None:
        self.module._merge_timings({"tests.test_a": 1.5})
        self.module._merge_timings({"tests.test_b": 2.5})
        payload = json.loads(self.module._TIMINGS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(payload, {"tests.test_a": 1.5, "tests.test_b": 2.5})


class TestRunPhaseModules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runner = _load_script("run_phase_modules.py", "nexo_run_phase_modules")

    def test_passing_module_writes_timings_and_returns_zero(self) -> None:
        timings_path = Path(self._tmp.name) / "timings.json"
        with patch.object(self.runner.subprocess, "run", return_value=type("R", (), {"returncode": 0})()):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                exit_code = self.runner.main(["--timings-out", str(timings_path), "fake_phase_ok"])
        self.assertEqual(exit_code, 0)
        payload = json.loads(timings_path.read_text(encoding="utf-8"))
        self.assertIn("fake_phase_ok", payload)
        self.assertGreaterEqual(payload["fake_phase_ok"], 0.0)

    def test_failing_module_returns_one_but_keeps_timings(self) -> None:
        timings_path = Path(self._tmp.name) / "timings.json"
        results = [type("R", (), {"returncode": 0})(), type("R", (), {"returncode": 1})()]
        with patch.object(self.runner.subprocess, "run", side_effect=results):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                exit_code = self.runner.main(["--timings-out", str(timings_path), "fake_phase_ok", "fake_phase_bad"])
        self.assertEqual(exit_code, 1)
        payload = json.loads(timings_path.read_text(encoding="utf-8"))
        self.assertEqual(set(payload), {"fake_phase_ok", "fake_phase_bad"})

    def test_tests_module_target_is_always_pytest_path(self) -> None:
        self.assertEqual(self.runner._module_to_test_target("tests.test_missing"), "tests/test_missing.py")
        self.assertEqual(self.runner._module_to_test_target("other.module"), "other.module")


class ModuleAvailableGuardTests(unittest.TestCase):
    """NX-18: un directorio stale del repo (p. ej. build/) no debe contar como
    modulo instalado en el preflight de full."""

    def setUp(self) -> None:
        self.runner = _load_script("test_phases.py", "test_phases_guard_under_test")

    def _namespace_spec(self, locations: list[str]):
        return type(
            "Spec",
            (),
            {"origin": None, "loader": None, "submodule_search_locations": locations},
        )()

    def test_stale_repo_dir_counts_as_missing(self) -> None:
        stale = str(self.runner.ROOT / "build")
        spec = self._namespace_spec([stale])
        with patch.object(self.runner.importlib.util, "find_spec", return_value=spec):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(self.runner._module_available("build"))

    def test_real_installed_module_counts_as_available(self) -> None:
        # json es stdlib: spec regular con origin -> disponible.
        self.assertTrue(self.runner._module_available("json"))

    def test_namespace_outside_root_counts_as_available(self) -> None:
        spec = self._namespace_spec([str(Path(tempfile.gettempdir()) / "buildpkg")])
        with patch.object(self.runner.importlib.util, "find_spec", return_value=spec):
            self.assertTrue(self.runner._module_available("build"))


if __name__ == "__main__":
    unittest.main()
