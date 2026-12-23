from __future__ import annotations

import pytest

from nexo.conversation_scope import PermissionMode
from tests.test_file_mutation_workspace_fences import Env


def project(tmp_path, mode=PermissionMode.AUTOMATIC):
    env = Env(tmp_path, mode)
    tests = env.working / "tests"
    tests.mkdir()
    (tests / "__init__.py").write_text("")
    for name, passing in [("good", True), ("bad", False)]:
        (tests / f"test_{name}.py").write_text(
            f"import unittest\nclass T(unittest.TestCase):\n    def test_it(self): self.assertTrue({passing})\n"
        )
    return env


def test_selected_tests_run_the_requested_file_instead_of_the_whole_suite(tmp_path):
    env = project(tmp_path)
    focused = env.registry.execute("run_tests", paths=["tests/test_good.py"], _source="composer")
    assert focused.status == "ok", focused
    assert focused.artifacts["returncode"] == 0
    assert "test_good.py" in str(focused.artifacts["command"])
    full = env.registry.execute("run_tests", _source="composer")
    assert full.artifacts["returncode"] != 0


@pytest.mark.parametrize(
    "paths", [["../outside.py"], ["/outside.py"], ["C:/outside.py"], ["--help"], [], "tests/test_good.py"]
)
def test_selected_tests_reject_untrusted_targets(tmp_path, paths):
    env = project(tmp_path)
    result = env.registry.execute("run_tests", paths=paths, _source="composer")
    assert result.status != "ok"


def test_selected_tests_preserve_approval_and_workspace_lock(tmp_path):
    env = project(tmp_path, PermissionMode.ASK)
    result = env.registry.execute("run_tests", paths=["tests/test_good.py"], _source="composer")
    assert result.requires_approval
    env.lock("other")
    locked = env.registry.execute("run_tests", paths=["tests/test_good.py"], approved=True, _source="composer")
    assert locked.status == "blocked"


def test_selected_test_cannot_inject_a_runner_option(tmp_path):
    env = project(tmp_path)
    (env.working / "--help").write_text("not a test")
    result = env.registry.execute("run_tests", paths=["./--help"], _source="composer")
    assert result.status != "ok"


def test_full_suite_alias_cannot_be_narrowed_by_paths(tmp_path):
    env = project(tmp_path)
    result = env.registry.execute("run_full_test_suite", paths=["tests/test_good.py"], _source="composer")
    assert result.status != "ok"


def test_selected_test_path_with_spaces_stays_one_argv_argument(tmp_path):
    env = project(tmp_path)
    path = env.working / "tests" / "test good.py"
    path.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_it(self): self.assertTrue(True)\n")
    result = env.registry.execute("run_tests", paths=["tests/test good.py"], _source="composer")
    assert result.status == "ok", result
    assert result.artifacts["returncode"] == 0
