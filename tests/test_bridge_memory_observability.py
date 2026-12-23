"""memory.get y observability.get con engine real y datos escritos por las APIs reales del runtime."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from nexo.core import ChatbotEngine
from tests.test_bridge_graph import _Client


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        (root / "app.py").write_text("def total(a, b):\n    return a + b\n", encoding="utf-8")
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


def _get(client, kind, event, field):
    result = client.call(kind)[-1]
    assert result["type"] == event, result
    return result[field]


def test_memory_snapshot_reports_real_patterns_risk_dream_and_index(client):
    first = _get(client, "memory.get", "memory.snapshot", "memory")
    assert first["operational"]["available"] and first["operational"]["failures"] == []
    assert first["risk"] == [] and first["dream"]["available"]
    engine = client.engines["a"]
    memory = engine.agent_runtime.operational_memory
    memory.record_failure(
        module_path="app.py",
        error_signature="TypeError: total() token=sk-abc123456789",
        successful_fix_summary="tipar b",
    )
    memory.record_repair(module_path="app.py", change_type="FILE_WRITE", tests_passed=True, attempts=1)
    memory.set_preferred_effort("high")
    engine.learning_profile = replace(
        engine.learning_profile, module_risk_scores={"app.py": 0.8, "util.py": 0.2, "x.py": 7}
    )
    engine.inventory.refresh()
    snapshot = _get(client, "memory.get", "memory.snapshot", "memory")
    [failure] = snapshot["operational"]["failures"]
    assert (
        failure["module"] == "app.py" and failure["fix"] == "tipar b" and "sk-abc123456789" not in failure["signature"]
    )
    [repair] = snapshot["operational"]["repairs"]
    assert repair["change"] == "FILE_WRITE" and repair["tests_passed"] is True
    assert {"key": "effort", "value": "high"} in snapshot["operational"]["preferences"]
    assert snapshot["risk"] == [
        {"module": "x.py", "score": 1.0},
        {"module": "app.py", "score": 0.8},
        {"module": "util.py", "score": 0.2},
    ]
    index = snapshot["index"]
    assert index["available"] and index["file_count"] >= 1 and index["chunk_count"] >= 1 and index["updated_at"]
    assert isinstance(index["semantic_search"], bool)
    dream = snapshot["dream"]
    assert set(dream) == {"available", "due", "last_dream_at", "seconds_until_due", "turns_until_due", "reasons"}


def test_observability_snapshot_reads_history_without_lock_tokens(client):
    _get(client, "observability.get", "observability.snapshot", "observability")
    engine = client.engines["a"]
    runtime = engine.agent_runtime
    engine.activity_logger.info("mision iniciada api_key=sk-zzz999999999")
    engine.activity_logger.error("validacion fallida")
    data_dir = engine.project_context.profile.data_dir
    (data_dir / "web_audit.jsonl").write_text(
        json.dumps(
            {
                "tool": "web_fetch",
                "url": "https://docs.python.org/3/",
                "timestamp": "2026-10-23T10:00:00Z",
                "purpose": "docs",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    job = runtime.create_job(
        kind="task",
        objective="Arreglar pagos",
        input_query="x",
        artifacts={"model_alias": "coder", "llm_usage": {"estimated_tokens": 1234}},
    )
    acquired = runtime.workspace_locks.acquire(job_id=job.job_id, targets=("app.py",), mode="write")
    assert acquired.ok
    view = _get(client, "observability.get", "observability.snapshot", "observability")
    log = view["activity_log"]
    assert (
        log["available"] and log["lines"][0]["level"] == "ERROR" and log["lines"][0]["message"] == "validacion fallida"
    )
    assert all("sk-zzz999999999" not in line["message"] for line in log["lines"])
    assert {
        "kind": "web",
        "at": "2026-10-23T10:00:00Z",
        "target": "https://docs.python.org/3/",
        "event": "web_fetch",
        "detail": "docs",
    } in view["egress"]
    assert view["provider_egress_scope"] == "persistent"
    [lock] = view["locks"]
    assert lock["target"].endswith("app.py") and lock["owner_job_id"] == job.job_id and lock["mode"] == "write"
    assert "lock_token" not in json.dumps(view)
    run = next(item for item in view["runs"] if item["job_id"] == job.job_id)
    assert run["model"] == "coder" and run["tokens"] == 1234 and run["status"] == "queued"
    assert {"model": "coder", "jobs": 1} in view["metrics"]["models"]
    assert view["metrics"]["estimated_tokens"] >= 1234


@pytest.mark.parametrize("kind", ["memory.get", "observability.get"])
def test_views_reject_unknown_fields_and_require_registration(client, tmp_path, kind):
    result = client.call(kind, path="/etc")[-1]
    assert result["type"] == "error" and "no admitidos" in result["message"]
    bare = _Client(tmp_path / "bare", wired=False)
    try:
        assert bare.call(kind)[-1]["type"] == "error"
    finally:
        bare.mux.close()


def test_real_stdio_sidecar_serves_memory_and_observability_views(tmp_path):
    """Sidecar real (nexo.cli bridge --workspace): ambas vistas responden por NDJSON con su feature."""

    import os
    import queue
    import subprocess
    import sys
    import threading
    import time
    from pathlib import Path

    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("x = 1\n", encoding="utf-8")
    repo = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(repo), "NEXO_GRAPH_ENABLED": "0"}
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

    def call(message, timeout=60):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = received.get(timeout=0.5)
            except queue.Empty:
                continue
            if event.get("id") == message["id"]:
                return event
        raise AssertionError(message["type"])

    try:
        process.stdin.write(json.dumps({"type": "hello", "id": "h"}) + "\n")
        process.stdin.flush()
        memory = call({"type": "memory.get", "id": "m", "conversation_id": "c1"})
        assert memory["type"] == "memory.snapshot", memory
        assert memory["memory"]["operational"]["available"] and memory["memory"]["dream"]["available"]
        view = call({"type": "observability.get", "id": "o", "conversation_id": "c1"})
        assert view["type"] == "observability.snapshot", view
        assert view["observability"]["provider_egress_scope"] == "persistent"
        assert "lock_token" not in json.dumps(view)
    finally:
        process.stdin.close()
        process.wait(timeout=60)
        process.stdout.close()
