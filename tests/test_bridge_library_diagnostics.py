"""library.* y diagnostics.* con engine real: catalogos, activacion de skills y doctor/product-check."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nexo.core import ChatbotEngine
from nexo.skills.selector import select_builtin_skills
from tests.test_bridge_graph import _Client


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")  # sin red: el doctor informa, no espera

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        (root / "app.py").write_text("x = 1\n", encoding="utf-8")
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    result = _Client(tmp_path, engine_factory=factory)
    yield result
    result.mux.close()


def _library(client, **args):
    result = client.call("library.skill.set" if args else "library.get", **args)[-1]
    assert result["type"] == "library.snapshot", result
    return result["library"]


def test_library_lists_real_catalogs_and_mcp_without_starting_a_server(client):
    library = _library(client)
    skills = {item["id"]: item for item in library["skills"]["entries"]}
    assert "code-review" in skills and all(item["enabled"] for item in skills.values())
    # El SHA-256 se entrega tal cual: el redactor lo tomaba por un token y la Biblioteca mostraba [REDACTED_TOKEN].
    assert re.fullmatch(r"[0-9a-f]{64}", skills["code-review"]["digest_sha256"] or "")
    assert skills["code-review"]["status"] == "available"
    assert {item["id"] for item in library["extras"]["catalog"]} == {"document-conversion", "universal-extraction"}
    assert library["extras"]["installed"] == [] and not any(item["installed"] for item in library["extras"]["catalog"])
    assert library["plugins"]["entries"] == []
    mcp = library["mcp"]
    assert mcp["tools"] and all(
        set(tool) == {"name", "description", "risk_class", "requires_approval"} for tool in mcp["tools"]
    )
    assert any(tool["requires_approval"] for tool in mcp["tools"]) and mcp["pending_approvals"] == []
    assert "-m nexo.mcp_server --workspace" in mcp["command"] and mcp["command"].endswith("--enable")


def test_library_projects_hook_approval_and_redacted_outcome(client):
    from nexo.hooks import HookRegistry, HookRunner

    assert _library(client)["hooks"] == {"entries": [], "truncated": False, "error": None}
    project = client.engines["a"].project_context
    registry = HookRegistry(project)
    script = project.profile.root_path / "check.py"
    script.write_text("print('OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456789')\n", encoding="utf-8")
    staged = registry.request_registration("PreToolUse", "check.py", hook_id="read-check")
    pending = _library(client)["hooks"]["entries"][0]
    assert pending["status"] == "awaiting_approval" and not pending["approved"]
    assert pending["authorization"] == "confirm_strict" and pending["origin"] == "human"
    assert staged.confirmation_token not in json.dumps(pending)

    approved = registry.approve_registration("read-check", confirmation_token=staged.confirmation_token, origin="human")
    assert approved.status == "approved"
    assert not HookRunner(project).run_event("PreToolUse", tool_name="read_file").blocked
    row = _library(client)["hooks"]["entries"][0]
    assert row["approved"] and row["phase"] == "PreToolUse" and row["last_status"] == "ok"
    assert re.fullmatch(r"[0-9a-f]{64}", row["digest_sha256"])
    assert "sk-proj-" not in row["last_output"]
    assert row["last_run_at"]

    registry.revoke("read-check")
    revoked = _library(client)["hooks"]["entries"][0]
    assert revoked["status"] == "revoked" and not revoked["approved"]
    assert revoked["last_status"] == "ok"


def test_skill_toggle_is_the_real_project_state_used_by_the_selector(client, tmp_path):
    _library(client)
    root = tmp_path / "a"
    assert "code-review" in [
        r.manifest.skill_id
        for r in select_builtin_skills(root, "revisa el codigo", mode="REVIEW", explicit_ids=("code-review",))
    ]
    off = _library(client, skill_id="code-review", enabled=False)
    assert next(item for item in off["skills"]["entries"] if item["id"] == "code-review")["enabled"] is False
    assert "code-review" not in [
        r.manifest.skill_id
        for r in select_builtin_skills(root, "revisa el codigo", mode="REVIEW", explicit_ids=("code-review",))
    ]
    on = _library(client, skill_id="code-review", enabled=True)
    assert next(item for item in on["skills"]["entries"] if item["id"] == "code-review")["enabled"] is True
    for bad in (
        {"skill_id": "../x", "enabled": True},
        {"skill_id": "no-existe", "enabled": True},
        {"skill_id": "code-review", "enabled": "no"},
    ):
        assert client.call("library.skill.set", **bad)[-1]["type"] == "error"


def test_diagnostics_snapshot_is_real_and_reports_without_fake_updates(client):
    result = client.call("diagnostics.get")[-1]
    assert result["type"] == "diagnostics.snapshot", result
    view = result["diagnostics"]
    assert view["nexo_version"] and view["protocol_version"] == "0.7.0"
    assert view["license"]["edition"] and view["license"]["status"]
    assert set(view["isolation"]) == {"available", "kind", "provider", "real", "reason", "risk_profile"}
    assert view["api"]["port"] == 7654 and isinstance(view["api"]["listening"], bool)
    assert view["updates"] == {"current_version": view["nexo_version"], "check_available": False}


def test_diagnostics_snapshot_does_not_block_when_isolation_probe_is_pending(client):
    from types import SimpleNamespace

    from nexo.bridge.handlers.diagnostics import build_diagnostics_snapshot

    real_engine = client.call("diagnostics.get")  # aseguro engine construido
    assert real_engine[-1]["type"] == "diagnostics.snapshot"
    engine = client.engines["a"]
    resolved: list[bool] = []

    def _boom() -> dict[str, object]:
        raise AssertionError("diagnostics.get no debe sondear aislamiento de forma bloqueante")

    stub_runner = SimpleNamespace(
        isolation_if_known=None,
        resolve_isolation_in_background=lambda: resolved.append(True),
        isolation_status=_boom,
        risk_policy=SimpleNamespace(risk_profile="untrusted_repo"),
    )
    stub_engine = SimpleNamespace(project_context=engine.project_context, shell_runner=stub_runner)
    snapshot = build_diagnostics_snapshot(SimpleNamespace(session=lambda: SimpleNamespace(engine=stub_engine)))

    assert snapshot["isolation"] == {
        "available": False,
        "kind": "unknown",
        "provider": "unknown",
        "real": False,
        "reason": "detecting",
        "risk_profile": "untrusted_repo",
    }
    assert resolved == [True]


def _run(client, check, timeout=240):
    """diagnostics.run emite progreso correlado antes del informe: se espera al informe o a un error."""
    import time

    client.events.clear()
    client.mux.handle({"type": "diagnostics.run", "conversation_id": "a", "id": "request", "check": check})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done = [
            e for e in list(client.events) if e.get("id") == "request" and e["type"] in {"diagnostics.report", "error"}
        ]
        if done:
            return [e for e in list(client.events) if e.get("id") == "request"]
        time.sleep(0.05)
    raise AssertionError([e["type"] for e in client.events])


def test_doctor_streams_each_check_and_product_check_writes_into_the_data_dir(client, tmp_path):
    events = _run(client, "doctor")
    progress = [event["check"] for event in events if event["type"] == "diagnostics.progress"]
    report = events[-1]
    assert report["type"] == "diagnostics.report", report
    assert progress and len(progress) == len(report["report"]["checks"])
    assert report["report"]["kind"] == "doctor" and report["report"]["status"] in {"OK", "WARN", "FAIL"}
    product = _run(client, "product")[-1]
    assert product["type"] == "diagnostics.report", product
    assert product["report"]["kind"] == "product" and product["report"]["checks"]
    json_path = product["report"]["json_path"]
    assert json_path and "product-check" in json_path and not (tmp_path / "a" / ".test_tmp").exists()
    assert json.loads(Path(json_path).read_text(encoding="utf-8"))["name"] == "nexo.product_check"


@pytest.mark.parametrize(
    ("kind", "args"),
    [("library.get", {"path": "/"}), ("diagnostics.get", {"x": 1}), ("diagnostics.run", {"check": "rm"})],
)
def test_rejects_unknown_fields_and_checks(client, kind, args):
    assert client.call(kind, **args)[-1]["type"] == "error"


def test_real_stdio_sidecar_serves_library_and_runs_the_doctor(tmp_path):
    """Sidecar real: catalogos, activacion de Skill y doctor con progreso por NDJSON."""

    import os
    import queue
    import subprocess
    import sys
    import threading
    import time

    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("x = 1\n", encoding="utf-8")
    repo = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(repo), "NEXO_GRAPH_ENABLED": "0", "OLLAMA_BASE_URL": "http://127.0.0.1:9"}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "nexo.cli",
            "bridge",
            "--data-root",
            str(tmp_path / "data"),
            "--conversation-id",
            "c1",
            "--workspace",
            str(project),
        ],
        cwd=str(repo),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    received: queue.Queue = queue.Queue()
    threading.Thread(
        target=lambda: [received.put(json.loads(line)) for line in process.stdout if line.strip()], daemon=True
    ).start()

    def call(message, final, timeout=180):
        process.stdin.write(json.dumps({"conversation_id": "c1", **message}) + "\n")
        process.stdin.flush()
        seen, deadline = [], time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = received.get(timeout=0.5)
            except queue.Empty:
                continue
            if event.get("id") == message["id"]:
                seen.append(event)
                if event["type"] in {final, "error"}:
                    return seen
        raise AssertionError(message["type"])

    try:
        process.stdin.write(json.dumps({"type": "hello", "id": "h"}) + "\n")
        process.stdin.flush()
        library = call({"type": "library.get", "id": "l"}, "library.snapshot")[-1]
        assert library["type"] == "library.snapshot" and library["library"]["skills"]["entries"]
        off = call(
            {"type": "library.skill.set", "id": "s", "skill_id": "code-review", "enabled": False}, "library.snapshot"
        )[-1]
        assert next(e for e in off["library"]["skills"]["entries"] if e["id"] == "code-review")["enabled"] is False
        doctor = call({"type": "diagnostics.run", "id": "d", "check": "doctor"}, "diagnostics.report")
        assert doctor[-1]["type"] == "diagnostics.report", doctor[-1]
        assert [e["type"] for e in doctor].count("diagnostics.progress") == len(doctor[-1]["report"]["checks"])
    finally:
        process.stdin.close()
        process.wait(timeout=60)
        process.stdout.close()
