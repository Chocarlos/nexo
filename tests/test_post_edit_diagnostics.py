from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from nexo.conversation_scope import PermissionMode
from nexo.tool_observation_hints import post_write_diagnostics
from tests.test_file_mutation_workspace_fences import Env


@pytest.mark.parametrize(
    ("name", "original", "bad", "language"),
    [
        ("sample.py", b"x = 1\\n", "x = (", "AST"),
        ("sample.json", b'{"x": 1}', '{"x": ', "JSON"),
    ],
)
def test_multi_edit_diagnostics_report_position_and_elapsed_time(
    tmp_path: Path, name: str, original: bytes, bad: str, language: str
) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    path = env.working / name
    path.write_bytes(original)
    result = env.registry.execute(
        "multi_edit_file",
        _source="turn_tool_loop",
        path=str(path),
        expected_sha256=hashlib.sha256(original).hexdigest(),
        edits=[{"search": original.decode(), "replace": bad}],
    )
    assert result.ok
    assert path.read_text(encoding="utf-8") == bad
    assert result.artifacts["diagnostics_ms"] >= 0
    assert f"[Alerta {language}] {path.as_posix()}:1" in result.artifacts["post_write_diagnostics"]


def test_diagnostics_follow_nested_statement_suites(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").touch()
    source = tmp_path / "sample.py"
    source.write_text(
        "def nested():\n    match 1:\n        case 1:\n            import pkg.missing\n", encoding="utf-8"
    )
    alert = post_write_diagnostics(source, source.name, project_root=tmp_path)
    assert "sample.py:4 import local no resuelto: pkg.missing" in alert
