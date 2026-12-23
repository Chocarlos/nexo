"""F2.10: el doctor explica la carpeta de datos en uso y la migracion manual."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from nexo.doctor import OK, WARN, DoctorRunner


def _runner(workspace: Path) -> DoctorRunner:
    return DoctorRunner(workspace=workspace, requests_get=lambda *a, **k: None, which=lambda _: None)


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CHATBOT_", "NEXO_DATA_DIR"))}


def test_new_install_reports_nexo_data(tmp_path: Path) -> None:
    with patch.dict(os.environ, _clean_env(), clear=True):
        check = _runner(tmp_path)._check_data_dir()
    assert (check.name, check.status) == ("data_dir", OK)
    assert ".nexo_data" in check.message
    assert not (tmp_path / ".nexo_data").exists()


def test_legacy_dir_is_kept_and_migration_explained(tmp_path: Path) -> None:
    (tmp_path / ".chatbot_data").mkdir()
    with patch.dict(os.environ, _clean_env(), clear=True):
        check = _runner(tmp_path)._check_data_dir()
    assert check.status == OK
    assert ".chatbot_data" in check.message
    assert "renombra .chatbot_data a .nexo_data" in check.detail
    assert not (tmp_path / ".nexo_data").exists()


def test_both_dirs_warn_that_nexo_data_is_ignored(tmp_path: Path) -> None:
    (tmp_path / ".chatbot_data").mkdir()
    (tmp_path / ".nexo_data").mkdir()
    with patch.dict(os.environ, _clean_env(), clear=True):
        check = _runner(tmp_path)._check_data_dir()
    assert check.status == WARN and check.optional
    assert "ignora .nexo_data" in check.message


def test_legacy_env_vars_are_reported(tmp_path: Path) -> None:
    env = _clean_env() | {"CHATBOT_COMMAND_PLUGINS": "x.y"}
    with patch.dict(os.environ, env, clear=True):
        check = _runner(tmp_path)._check_data_dir()
    assert check.status == WARN
    assert "CHATBOT_COMMAND_PLUGINS" in check.detail


def test_doctor_run_includes_data_dir_check(tmp_path: Path) -> None:
    with patch.dict(os.environ, _clean_env(), clear=True):
        report = _runner(tmp_path).run()
    assert "data_dir" in [check.name for check in report.checks]
