from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import nexo.bridge as bridge
from nexo.bridge import _build_engine, _select_initial_conversation
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore


def test_bridge_without_workspace_uses_private_conversation_scratch(tmp_path: Path) -> None:
    technical_electron_dir = tmp_path / "nexo-desktop"
    technical_electron_dir.mkdir()

    engine = _build_engine(
        None,
        data_root=str(technical_electron_dir),
        conversation_id="packaged-startup",
    )

    scope = engine.conversation_scope
    assert scope is not None
    assert scope.project_id is None
    assert engine.project_context.profile.is_project is False
    assert engine.project_context.profile.root_path == scope.scratch_directory
    assert engine.project_context.profile.root_path != technical_electron_dir.resolve()
    assert engine.inventory.snapshot.files == []


def test_bridge_working_directory_is_not_implicitly_opened_or_indexed(tmp_path: Path) -> None:
    data_root = tmp_path / "native-data"
    working_directory = tmp_path / "user-files"
    working_directory.mkdir()
    (working_directory / "private.txt").write_text("not indexed", encoding="utf-8")

    engine = _build_engine(
        None,
        data_root=str(data_root),
        conversation_id="working-directory",
        working_directory=str(working_directory),
    )

    scope = engine.conversation_scope
    assert scope is not None
    assert scope.primary_working_directory == working_directory.resolve()
    assert scope.project_id is None
    assert engine.project_context.profile.is_project is False
    assert engine.inventory.snapshot.files == []


def test_legacy_workspace_only_bootstraps_one_conversation(monkeypatch, tmp_path: Path) -> None:
    workspace = tmp_path / "project-a"
    workspace.mkdir()
    calls: list[tuple[str, str | None, str | None]] = []

    def fake_build(
        selected_workspace,
        *,
        data_root=None,
        conversation_id="desktop-default",
        working_directory=None,
        resume_jobs=False,
    ):
        calls.append((conversation_id, selected_workspace, working_directory))
        return object()

    monkeypatch.setattr(bridge, "_build_engine", fake_build)
    factory = bridge._build_engine_factory(
        str(workspace),
        data_root=str(tmp_path / "data"),
        working_directory=None,
        bootstrap_conversation_id="a",
    )
    factory("a")
    factory("b")
    assert calls == [("a", str(workspace), None), ("b", None, None)]


def test_engine_factory_reuses_prebuilt_bootstrap_exactly_once(monkeypatch, tmp_path: Path) -> None:
    bootstrap = object()
    calls: list[str] = []

    def fake_build(_workspace, *, conversation_id, **_kwargs):
        calls.append(conversation_id)
        return object()

    monkeypatch.setattr(bridge, "_build_engine", fake_build)
    factory = bridge._build_engine_factory(
        None,
        data_root=str(tmp_path / "data"),
        working_directory=None,
        bootstrap_conversation_id="a",
        bootstrap_engine=bootstrap,
    )

    assert factory("a") is bootstrap
    second = factory("a")
    assert second is not bootstrap
    factory("b")
    assert calls == ["a", "b"]


def test_select_initial_conversation_preserves_persisted_active(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("desktop-default", activate=True)
    catalog.create("persisted-active", activate=True)

    assert _select_initial_conversation(catalog, "desktop-default") == "persisted-active"
    assert ConversationCatalog(ConversationScopeStore(tmp_path)).active_conversation_id == "persisted-active"


def test_select_initial_conversation_creates_fallback_only_for_fresh_catalog(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))

    assert _select_initial_conversation(catalog, "desktop-default") == "desktop-default"
    assert catalog.active_conversation_id == "desktop-default"


def test_select_initial_conversation_restores_archived_fallback(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("desktop-default", activate=True)
    catalog.archive("desktop-default")

    assert catalog.active_conversation_id is None
    assert _select_initial_conversation(catalog, "desktop-default") == "desktop-default"
    assert catalog.get("desktop-default").archived_at is None


def test_stdio_bridge_composes_all_production_ports_without_cloud_contact(monkeypatch, tmp_path: Path) -> None:
    bootstrap = SimpleNamespace(
        provider_registry=object(),
        settings=SimpleNamespace(),
        model_registry=SimpleNamespace(),
        client=object(),
    )
    built: list[dict[str, object]] = []
    server_kwargs: dict[str, object] = {}

    def fake_build(workspace, **kwargs):
        built.append({"workspace": workspace, **kwargs})
        return bootstrap

    class FakeServer:
        def __init__(self, **kwargs):
            server_kwargs.update(kwargs)

        def serve_forever(self):
            # La fabrica pertenece al host vivo; despues de salir ya esta cerrada.
            factory = cast(Callable[[str], object], server_kwargs["engine_factory"])
            assert factory("desktop-integration") is bootstrap
            factory.release("desktop-integration")
            return 23

    monkeypatch.setattr(bridge, "_build_engine", fake_build)
    monkeypatch.setattr(bridge, "BridgeStdioServer", FakeServer)

    result = bridge.run_stdio_bridge(
        [
            "--data-root",
            str(tmp_path / "native-data"),
            "--working-directory",
            str(tmp_path),
            "--conversation-id",
            "desktop-integration",
        ]
    )

    assert result == 23
    assert built == [
        {
            "workspace": None,
            "data_root": str((tmp_path / "native-data").resolve()),
            "conversation_id": "desktop-integration",
            "working_directory": str(tmp_path),
            "resume_jobs": False,
        }
    ]
    assert server_kwargs["initial_conversation_id"] == "desktop-integration"
    assert server_kwargs["stdout"] is not None
    for port in ("lifecycle", "attachments", "model_settings", "commands", "runtime_approvals"):
        assert server_kwargs[port] is not None


def test_stdio_bridge_rejects_conflicting_workspace_modes(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as raised:
        bridge.run_stdio_bridge(["--workspace", str(tmp_path), "--working-directory", str(tmp_path)])
    assert raised.value.code == 2


def test_stdio_bridge_fails_closed_without_provider_registry(monkeypatch, tmp_path: Path) -> None:
    bootstrap = SimpleNamespace(
        provider_registry=None,
        settings=SimpleNamespace(),
        model_registry=SimpleNamespace(),
        client=object(),
    )
    monkeypatch.setattr(bridge, "_build_engine", lambda *_args, **_kwargs: bootstrap)

    with pytest.raises(RuntimeError, match="ProviderRegistry"):
        bridge.run_stdio_bridge(["--data-root", str(tmp_path)])
