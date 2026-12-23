"""NEXO-2a4.30: los except que antes ocultaban errores ahora los registran (solo el tipo) o los propagan."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexo.core_runtime_support import CoreRuntimeSupportMixin
from nexo.http_handlers import tool_payloads

SECRET = "token-secreto-ghp_ABC123"


class _BrokenHandler:
    def _web_runner(self):
        raise RuntimeError(SECRET)


def test_web_tools_status_reports_structured_error_and_logs_only_the_type(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="nexo.http_handlers.tool_payloads"):
        payload = tool_payloads.web_tools_status(_BrokenHandler())
    assert payload["enabled"] is False
    assert payload["privacy_strict"] is True
    assert payload["error"] == "web_tools_unavailable"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and "RuntimeError" in warnings[0].getMessage()
    assert all(SECRET not in r.getMessage() and r.exc_info is None for r in warnings)


def test_web_audit_payload_reports_structured_error_and_logs_only_the_type(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="nexo.http_handlers.tool_payloads"):
        payload = tool_payloads.web_audit_payload(_BrokenHandler())
    assert payload["entries"] == []
    assert payload["count"] == 0
    assert payload["error"] == "web_audit_unavailable"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and "RuntimeError" in warnings[0].getMessage()
    assert all(SECRET not in r.getMessage() for r in warnings)


class _Scope:
    conversation_id = "c1"

    def open_as_project(self, path: Path, data_root: Path | None = None) -> _Scope:
        return self


class _Store:
    data_root = Path(".")

    def __init__(self, fail_on_rollback: bool) -> None:
        self.calls = 0
        self.fail_on_rollback = fail_on_rollback

    def update(self, conversation_id: str, fn):
        self.calls += 1
        if self.calls == 2 and self.fail_on_rollback:
            raise OSError(SECRET)
        return fn(_Scope())


def _fake_engine(store: _Store) -> SimpleNamespace:
    def boom(*_args):
        raise ValueError("engine nuevo no arranca")

    return SimpleNamespace(
        activity_logger=SimpleNamespace(info=lambda *_a, **_k: None),
        conversation_scope=_Scope(),
        conversation_scope_store=store,
        settings=SimpleNamespace(),
        _create_for_conversation_scope=boom,
    )


def test_open_project_failure_propagates_original_error_when_rollback_also_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = _fake_engine(_Store(fail_on_rollback=True))
    with patch("nexo.active_repos.default_active_repo_registry") as registry:
        registry.return_value.check_project_open.return_value = None
        with caplog.at_level(logging.DEBUG, logger="nexo.core_runtime_support"):
            with pytest.raises(ValueError, match="engine nuevo no arranca"):
                CoreRuntimeSupportMixin._open_project(engine, tmp_path)  # type: ignore[arg-type]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and "OSError" in warnings[0].getMessage()
    assert all(SECRET not in r.getMessage() for r in warnings)


def test_open_project_failure_rolls_back_scope_and_reraises(tmp_path: Path) -> None:
    store = _Store(fail_on_rollback=False)
    engine = _fake_engine(store)
    with patch("nexo.active_repos.default_active_repo_registry") as registry:
        registry.return_value.check_project_open.return_value = None
        with pytest.raises(ValueError, match="engine nuevo no arranca"):
            CoreRuntimeSupportMixin._open_project(engine, tmp_path)  # type: ignore[arg-type]
    assert store.calls == 2
