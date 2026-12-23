"""Cuatro ejemplos verificados de nexo exec en CI Windows/Ubuntu sobre nexo.exec/1 (I9.4)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import nexo.cli as cli
import nexo.cli_exec as cli_exec
import nexo.cli_sessions as cli_sessions
import nexo.headless_turn as headless_turn
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.headless_turn import (
    EXIT_COMPLETED,
    EXIT_NEEDS_APPROVAL,
    SCHEMA,
    run_headless_turn,
)
from nexo.llm_providers.base import ToolCall
from tests.fake_model_providers import FakeOllamaProvider


def _make_engine_factory(tool_scripts: tuple[tuple[ToolCall, ...], ...], reply: str):
    def _factory(scope: Any, store: Any) -> Any:
        engine = headless_turn._default_engine(scope, store)
        providers = {
            profile.alias: FakeOllamaProvider(
                alias=profile.alias,
                model=profile.model,
                response_text=reply,
                tool_scripts=tool_scripts,
            )
            for profile in engine.model_registry.iter_profiles()
        }
        registry = engine.model_caller.providers.providers
        registry.clear()
        registry.update(providers)
        return engine

    return _factory


def _patch_exec_harness(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tool_scripts: tuple[tuple[ToolCall, ...], ...] = ((),),
    reply: str = "Listo.",
) -> None:
    factory = _make_engine_factory(tool_scripts, reply)
    monkeypatch.setattr(cli_exec, "_has_explicit_flag", lambda argv, flag: flag in argv)

    def _wrapped(workspace: Path, objective: str, **kwargs: Any):
        kwargs["engine_factory"] = factory
        kwargs["register_project"] = False
        return run_headless_turn(workspace, objective, **kwargs)

    monkeypatch.setattr(cli_exec, "run_headless_turn", _wrapped)


def _setup_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / ".git").mkdir()
    (ws / "README.md").write_text("# Demo\nProyecto estable.\n", encoding="utf-8")
    (ws / "nota.txt").write_text("linea 1\n", encoding="utf-8")
    return ws


def test_docs_and_ci_wire_four_headless_examples() -> None:
    root = Path(__file__).resolve().parents[1]
    es_doc = (root / "docs" / "guide" / "commands.md").read_text(encoding="utf-8")
    en_doc = (root / "docs" / "guide" / "commands.en.md").read_text(encoding="utf-8")
    ci_yml = (root / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")

    for doc_text in (es_doc, en_doc):
        assert "--mode explicacion --permission ask --web off --json" in doc_text
        assert "--mode programacion --permission accept_edits --web off --json" in doc_text
        assert "--mode programacion --permission ask --web off --json" in doc_text
        assert "--conversation <conversation_id>" in doc_text

    assert "windows-latest" in ci_yml
    assert "ubuntu-latest" in ci_yml
    assert "tests/test_headless_examples_ci.py" in ci_yml


def test_headless_example_1_readonly_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    ws = _setup_workspace(tmp_path)
    data_root = tmp_path / "data1"
    _patch_exec_harness(monkeypatch, reply="Resumen README estable.")

    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "exec",
                "resume README.md sin editar archivos",
                "--workspace",
                str(ws),
                "--data-root",
                str(data_root),
                "--mode",
                "explicacion",
                "--permission",
                "ask",
                "--web",
                "off",
                "--json",
            ]
        )
    assert exited.value.code == EXIT_COMPLETED
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA
    assert payload["status"] == "completed"
    assert payload["changes"]["paths"] == []
    assert (ws / "nota.txt").read_text(encoding="utf-8") == "linea 1\n"


def test_headless_example_2_approved_edit_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    ws = _setup_workspace(tmp_path)
    data_root = tmp_path / "data2"
    diff = "--- a/nota.txt\n+++ b/nota.txt\n@@ -1 +1 @@\n-linea 1\n+linea 2\n"
    script = (
        (ToolCall(id="e1", name="apply_file_diff", arguments=json.dumps({"path": "nota.txt", "diff": diff})),),
        (),
    )
    _patch_exec_harness(monkeypatch, tool_scripts=script, reply="Nota actualizada.")

    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "exec",
                "actualiza nota.txt",
                "--workspace",
                str(ws),
                "--data-root",
                str(data_root),
                "--mode",
                "programacion",
                "--permission",
                "accept_edits",
                "--web",
                "off",
                "--json",
            ]
        )
    assert exited.value.code == EXIT_COMPLETED
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA
    assert payload["status"] == "completed"
    assert payload["changes"]["paths"] == ["nota.txt"]
    assert "-linea 1" in payload["changes"]["diff"]
    assert (ws / "nota.txt").read_text(encoding="utf-8") == "linea 2\n"


def test_headless_example_3_denial_needs_approval_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    ws = _setup_workspace(tmp_path)
    data_root = tmp_path / "data3"
    diff = "--- a/nota.txt\n+++ b/nota.txt\n@@ -1 +1 @@\n-linea 1\n+linea bloqueada\n"
    script = (
        (ToolCall(id="e2", name="apply_file_diff", arguments=json.dumps({"path": "nota.txt", "diff": diff})),),
        (),
    )
    _patch_exec_harness(monkeypatch, tool_scripts=script, reply="Requiere aprobacion.")

    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "exec",
                "edita nota.txt",
                "--workspace",
                str(ws),
                "--data-root",
                str(data_root),
                "--mode",
                "programacion",
                "--permission",
                "ask",
                "--web",
                "off",
                "--json",
            ]
        )
    assert exited.value.code == EXIT_NEEDS_APPROVAL
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA
    assert payload["status"] == "needs_approval"
    assert payload["exit_code"] == EXIT_NEEDS_APPROVAL
    assert (ws / "nota.txt").read_text(encoding="utf-8") == "linea 1\n"


def test_headless_example_4_resume_conversation_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    ws = _setup_workspace(tmp_path)
    data_root = tmp_path / "data4"
    store = ConversationScopeStore(data_root)
    catalog = ConversationCatalog(store)
    conv_id = catalog.create("exec-resume-1", title="Reanudacion Headless", activate=True).conversation_id
    store.update(
        conv_id,
        lambda s: replace(s, primary_working_directory=ws, permission_mode=PermissionMode.ASK),
    )

    class _FakeResumeContext:
        def __init__(self, _root: Path, initial_conversation_id: str | None = None) -> None:
            del initial_conversation_id
            self.catalog = catalog
            self.scope_store = store
            self.cursor = 0
            self.emitted: list[dict[str, object]] = []
            self.engine_seen: list[str] = []

            class _ResumeEngine:
                def __init__(self, scope, outer) -> None:
                    self.conversation_scope = scope
                    self.session = type("_S", (), {"messages": [], "tool_events": []})()
                    self.pending_patch = None
                    self.pending_action = None
                    self.pending_plan = None
                    self.agent_runtime = None
                    self.event_bus = None
                    self._outer = outer

                def process(self, text: str, **_kwargs: Any) -> str:
                    self._outer.engine_seen.append(text)
                    self.session.messages.append({"role": "user", "content": text})
                    self.session.messages.append({"role": "assistant", "content": "Verificacion reanudada OK."})
                    return "Verificacion reanudada OK."

                def close(self) -> None:
                    return None

            self.multiplexer = BridgeMultiplexer(
                engine_factory=lambda cid: _ResumeEngine(store.load(cid), self),
                emit=self.emitted.append,
                initial_conversation_id=conv_id,
                lifecycle=ConversationCatalogLifecycleAdapter(catalog),
            )
            self.client = self

        def is_foreign(self, conversation_id: str) -> bool:
            del conversation_id
            return False

        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            self.multiplexer.close()

        def event_cursor(self) -> int:
            return len(self.emitted)

        def events_since(self, cursor: int) -> list[dict[str, object]]:
            return list(self.emitted[cursor:])

        def request_until(self, req_type: str, *, done, timeout: float = 10.0, **payload: Any):
            cursor = self.event_cursor()
            req_id = self.send(req_type, **payload)
            evs = self.wait_for(lambda window: done(window, req_id), cursor=cursor, timeout=timeout)
            return req_id, evs

        def send(self, req_type: str, **payload: Any) -> int:
            req_id = len(self.emitted) + 1
            self.multiplexer.handle({"type": req_type, "id": req_id, **payload})
            if req_type == "chat":
                self.multiplexer.wait(2)
            return req_id

        def wait_for(self, predicate, *, cursor: int = 0, timeout: float = 10.0):
            del timeout
            evs = self.events_since(cursor)
            assert predicate(evs)
            return evs

    monkeypatch.setattr(cli_sessions, "CliBridgeContext", _FakeResumeContext)

    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "exec",
                "continua con la verificacion",
                "--conversation",
                conv_id,
                "--workspace",
                str(ws),
                "--data-root",
                str(data_root),
                "--permission",
                "ask",
                "--web",
                "off",
                "--json",
            ]
        )
    assert exited.value.code == EXIT_COMPLETED
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA
    assert payload["status"] == "completed"
    assert payload["conversation_id"] == conv_id
    assert "Verificacion reanudada OK." in payload["response"]
