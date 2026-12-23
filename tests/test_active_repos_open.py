"""NEXO-2a4.23: el limite C3 de repos activos se aplica al abrir proyectos y falla cerrado si el JSON se corrompe."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

from nexo.active_repos import ActiveRepoRegistry, default_active_repo_registry
from nexo.core import ChatbotEngine
from nexo.licensing import (
    LICENSE_ENFORCEMENT_ENV,
    Entitlements,
    LicenseGate,
    LicenseService,
    LicenseSnapshot,
)
from tests.http_test_utils import start_loopback_server


def _free_snapshot(limit: int = 1) -> LicenseSnapshot:
    return LicenseSnapshot(
        edition="free",
        effective_edition="free",
        status="valid",
        source="mock",
        entitlements=Entitlements(edition="free", limits={"max_active_repositories": limit}),
    )


@pytest.fixture
def enforced(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    with patch.object(LicenseService, "status", return_value=_free_snapshot(1)):
        yield


def _registry(tmp_path: Path) -> ActiveRepoRegistry:
    return ActiveRepoRegistry(tmp_path / "active_repos.json", license_gate=LicenseGate())


def test_corrupt_registry_fails_closed_and_preserves_file(tmp_path: Path, enforced) -> None:
    registry = _registry(tmp_path)
    registry.registry_path.write_text("{no es json", encoding="utf-8")

    ok, message = registry.register(tmp_path / "repo1")

    assert ok is False
    assert "corrupto" in message.lower()
    assert (tmp_path / "active_repos.json.corrupt").read_text(encoding="utf-8") == "{no es json"
    assert registry.active_repos() == []  # el original se aparto, sin perder el contenido


def test_semantically_corrupt_registry_also_fails_closed(tmp_path: Path, enforced) -> None:
    registry = _registry(tmp_path)
    registry.registry_path.write_text(json.dumps({"repos": "no es lista"}), encoding="utf-8")

    ok, _ = registry.register(tmp_path / "repo1")

    assert ok is False
    assert (tmp_path / "active_repos.json.corrupt").exists()


def test_corrupt_registry_does_not_break_free_use_without_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "0")
    registry = _registry(tmp_path)
    registry.registry_path.write_text("{no es json", encoding="utf-8")

    ok, _ = registry.register(tmp_path / "repo1")

    assert ok is True


def test_runtime_open_project_registers_repo_and_enforces_limit(tmp_path: Path, enforced) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    engine = ChatbotEngine.create_for_conversation(conversation_id="c3-open", data_root=tmp_path / "data")
    try:
        assert "Proyecto abierto" in engine._open_project(repo_a)
        assert default_active_repo_registry().active_repos() == [str(repo_a.resolve())]

        refused = engine._open_project(repo_b)
        assert "Limite" in refused
        assert default_active_repo_registry().active_repos() == [str(repo_a.resolve())]
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()


def test_http_workspace_open_registers_repo_and_enforces_limit(tmp_path: Path, enforced) -> None:
    from nexo.agent_runtime import AgentRuntime

    root = tmp_path / "root"
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    for d in (root, repo_a, repo_b):
        d.mkdir()
    runtime = AgentRuntime.for_project(project_root=root, data_dir=root / ".nexo")
    engine = ChatbotEngine.create_for_conversation(conversation_id="c3-http", data_root=tmp_path / "data")
    server, port = start_loopback_server(runtime, engine=engine, auth_token="tok")

    def post(path: Path) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/workspace/open",
            data=json.dumps({"path": str(path)}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer tok"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        assert post(repo_a)[0] == 200
        assert default_active_repo_registry().active_repos() == [str(repo_a.resolve())]
        status, body = post(repo_b)
        assert status in (400, 403, 409)
        assert "Limite" in json.dumps(body)
        assert default_active_repo_registry().active_repos() == [str(repo_a.resolve())]
    finally:
        server.shutdown()
        server.server_close()
        close = getattr(engine, "close", None)
        if callable(close):
            close()


def test_check_project_open_degrades_on_unexpected_error_without_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "0")
    registry = _registry(tmp_path)
    with patch.object(ActiveRepoRegistry, "register", side_effect=RuntimeError("boom")):
        assert registry.check_project_open(tmp_path) == ""


def test_check_project_open_fails_closed_on_unexpected_error_with_limit(tmp_path: Path, enforced) -> None:
    registry = _registry(tmp_path)
    with patch.object(ActiveRepoRegistry, "register", side_effect=RuntimeError("boom")):
        assert "RuntimeError" in registry.check_project_open(tmp_path)


def test_open_as_project_tool_reports_limit_as_blocked_not_ok(tmp_path: Path, enforced) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    engine = ChatbotEngine.create_for_conversation(conversation_id="c3-tool", data_root=tmp_path / "data")
    try:
        first = engine.tool_registry.open_as_project(str(repo_a), approved=True)
        assert first.status == "ok", first.output
        refused = engine.tool_registry.open_as_project(str(repo_b), approved=True)
        assert refused.status == "blocked"
        assert refused.blocked_reason == "project_open_refused"
        assert "Limite" in refused.output
        assert default_active_repo_registry().active_repos() == [str(repo_a.resolve())]
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()
