"""review.get: worktrees, conflictos, git y puntos de restauracion con fuentes reales."""

from __future__ import annotations

import subprocess

import pytest

from nexo.core import ChatbotEngine
from nexo.git_workflow import managed_worktree_root
from tests.test_bridge_graph import _Client


def _git(cwd, *args):
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        if not (root / ".git").exists():
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(root, "init", "-q", "-b", "main")
            _git(root, "add", "app.py")
            _git(root, "commit", "-q", "-m", "inicio")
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


def _review(client):
    result = client.call("review.get")[-1]
    assert result["type"] == "review.snapshot", result
    return result["review"]


def test_review_reports_git_worktrees_with_their_mission_and_conflicts(client, tmp_path):
    first = _review(client)
    assert first["git_available"] and first["reason"] is None
    assert first["git"]["branch"] == "main" and first["git"]["commits"]
    assert [row["current"] for row in first["worktrees"]] == [True]
    assert first["conflicts"] == [] and first["restore_points"] == []

    root = tmp_path / "a"
    (root / "app.py").write_text("x = 2\n", encoding="utf-8")
    (root / "nuevo.py").write_text("y = 1\n", encoding="utf-8")
    managed = managed_worktree_root(root) / "feature-x"
    _git(root, "worktree", "add", "-q", "-b", "feature-x", str(managed))
    (managed / "extra.py").write_text("z = 1\n", encoding="utf-8")

    runtime = client.engines["a"].agent_runtime
    owner = runtime.create_job(
        kind="mission",
        objective="Refactor del modulo app",
        input_query="refactor",
        artifacts={"worktree": {"name": "feature-x"}},
    )
    blocked = runtime.create_job(kind="mission", objective="Otra mision", input_query="otra")
    assert runtime.workspace_locks.acquire(job_id=owner.job_id, targets=("app.py",), mode="write").ok
    contested = runtime.workspace_locks.acquire(job_id=blocked.job_id, targets=("app.py",), mode="write")
    assert not contested.ok
    runtime.conflict_resolution.register_conflict(
        job_id=blocked.job_id,
        targets=("app.py",),
        requested_mode="write",
        action_type="write_file",
        risk_class="FILE_WRITE",
        lock_result=contested,
    )

    review = _review(client)
    assert review["git"]["unstaged"] == ["app.py"] and review["git"]["untracked"] == ["nuevo.py"]
    rows = {row["branch"]: row for row in review["worktrees"]}
    assert set(rows) == {"main", "feature-x"}
    assert rows["main"]["changes"] == 2 and rows["main"]["job_id"] is None
    feature = rows["feature-x"]
    assert feature["job_id"] == owner.job_id and feature["mission"] == "Refactor del modulo app"
    assert feature["job_status"] == "queued" and feature["changes"] == 1 and not feature["current"]
    [conflict] = review["conflicts"]
    assert conflict["blocked_job_id"] == blocked.job_id and conflict["conflicting_job_ids"] == [owner.job_id]
    assert conflict["targets"] == ["app.py"] and conflict["state"] == "pending"


def test_review_lists_only_patches_observed_by_this_conversation(client):
    _review(client)
    session = client.mux._sessions["a"]
    details = {
        "changed_paths": ["app.py"],
        "rollback_available": True,
        "diff": "--- a/app.py\n+++ b/app.py\n",
        "risk_class": "FILE_WRITE",
    }
    with session._lock:
        session._turn_patches["patch_1"] = {"turn_id": "turn-1", "details": details}
        session._turn_patches["patch_2"] = {"turn_id": "turn-2", "details": {**details, "rollback_available": False}}
    points = _review(client)["restore_points"]
    assert [point["patch_id"] for point in points] == ["patch_2", "patch_1"]
    assert points[1] == {
        "patch_id": "patch_1",
        "turn_id": "turn-1",
        "created_at": None,
        "risk_class": "FILE_WRITE",
        "changed_paths": ["app.py"],
        "rollback_available": True,
        "rollback_status": None,
        "diff": "--- a/app.py\n+++ b/app.py\n",
    }
    assert points[0]["rollback_available"] is False


def test_review_without_git_still_answers_and_rejects_unknown_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    client = _Client(tmp_path, engine_factory=factory)
    try:
        review = _review(client)
        assert not review["git_available"] and review["reason"]
        assert review["git"] is None and review["worktrees"] == []
        rejected = client.call("review.get", path="/etc")[-1]
        assert rejected["type"] == "error" and "no admitidos" in rejected["message"]
    finally:
        client.mux.close()


def test_review_requires_real_registration(tmp_path):
    client = _Client(tmp_path, wired=False)
    try:
        assert client.call("review.get")[-1]["type"] == "error"
    finally:
        client.mux.close()


def _add_worktree(tmp_path, name):
    root = tmp_path / "a"
    path = managed_worktree_root(root) / name
    _git(root, "worktree", "add", "-q", "-b", name, str(path))
    return path


def test_worktree_removal_needs_a_single_use_grant_and_the_typed_token(client, tmp_path):
    _review(client)
    path = _add_worktree(tmp_path, "feature-x")
    row = next(item for item in _review(client)["worktrees"] if item["branch"] == "feature-x")
    assert row["removable"] is True
    first = client.call("review.worktree.remove", target="feature-x")[-1]
    assert first["type"] == "review.worktree.result", first
    plan = first["result"]
    assert plan["status"] == "approval_required" and plan["confirmation_token"] == "remove feature-x"
    assert plan["command"].startswith("git worktree remove") and path.exists()
    wrong = client.call(
        "review.worktree.remove", target="feature-x", approval_id=plan["approval_id"], confirmation_token="remove other"
    )[-1]
    assert wrong["type"] == "error" and path.exists()
    other = client.call(
        "review.worktree.remove",
        target="feature-y",
        approval_id=plan["approval_id"],
        confirmation_token="remove feature-y",
    )[-1]
    assert other["type"] == "error" and path.exists()
    done = client.call(
        "review.worktree.remove",
        target="feature-x",
        approval_id=plan["approval_id"],
        confirmation_token="remove feature-x",
    )[-1]
    assert done["type"] == "review.worktree.result" and done["result"]["status"] == "removed", done
    assert not path.exists()
    assert {item["branch"] for item in _review(client)["worktrees"]} == {"main"}
    replay = client.call(
        "review.worktree.remove",
        target="feature-x",
        approval_id=plan["approval_id"],
        confirmation_token="remove feature-x",
    )[-1]
    assert replay["type"] == "error"


def test_worktree_removal_refuses_active_missions_unmanaged_targets_and_dirty_trees(client, tmp_path):
    _review(client)
    busy = _add_worktree(tmp_path, "busy")
    dirty = _add_worktree(tmp_path, "dirty")
    (dirty / "extra.py").write_text("z = 1\n", encoding="utf-8")
    runtime = client.engines["a"].agent_runtime
    runtime.create_job(
        kind="mission", objective="Mision viva", input_query="viva", artifacts={"worktree": {"name": "busy"}}
    )
    rows = {item["branch"]: item for item in _review(client)["worktrees"]}
    assert rows["busy"]["removable"] is False and rows["main"]["removable"] is False
    active = client.call("review.worktree.remove", target="busy")[-1]
    assert active["type"] == "error" and "sigue activa" in active["message"] and busy.exists()
    for target in (str(tmp_path / "a"), "../a", ""):
        assert client.call("review.worktree.remove", target=target)[-1]["type"] == "error"
    assert client.call("review.worktree.remove", target="dirty", force=True)[-1]["type"] == "error"
    plan = client.call("review.worktree.remove", target="dirty")[-1]["result"]
    failed = client.call(
        "review.worktree.remove", target="dirty", approval_id=plan["approval_id"], confirmation_token="remove dirty"
    )[-1]
    assert failed["type"] == "review.worktree.result" and failed["result"]["status"] == "failed"
    assert failed["result"]["returncode"] != 0 and dirty.exists()


def test_prepared_cleanup_shows_the_planned_command_from_the_runtime_artifact(client, tmp_path):
    _review(client)
    path = _add_worktree(tmp_path, "done")
    runtime = client.engines["a"].agent_runtime
    job = runtime.create_job(
        kind="mission", objective="Terminada", input_query="t", artifacts={"worktree": {"name": "done"}}
    )
    cleanup = {
        "status": "pending_confirmation",
        "reason": "job_terminal",
        "argv": ["git", "worktree", "remove", str(path)],
    }
    runtime.job_store.save(job.with_runtime_payload(artifacts={"worktree_cleanup": cleanup}))
    row = next(item for item in _review(client)["worktrees"] if item["branch"] == "done")
    assert row["cleanup"] == {
        "status": "pending_confirmation",
        "reason": "job_terminal",
        "command": f"git worktree remove {path}",
    }
    assert row["removable"] is False  # la mision sigue en cola: no se ofrece borrar


def test_working_directory_not_opened_as_project_reports_a_stable_reason(tmp_path, monkeypatch):
    """Modo por defecto de Desktop (--working-directory sin abrir como proyecto): sin error ni git ajeno."""
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        (root / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(root, "init", "-q", "-b", "main")
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=False,
            resume_jobs=False,
        )

    client = _Client(tmp_path, engine_factory=factory)
    try:
        review = _review(client)
        assert review["reason"] == "project_not_open" and not review["git_available"]
        assert review["git"] is None and review["worktrees"] == [] and review["restore_points"] == []
        refused = client.call("review.worktree.remove", target="feature-x")[-1]
        assert refused["type"] == "error"
    finally:
        client.mux.close()


def test_real_stdio_sidecar_reviews_and_removes_a_managed_worktree(tmp_path):
    """Sidecar real (nexo.cli bridge) por NDJSON: git responde y git worktree remove no se cuelga."""

    import json
    import os
    import queue
    import sys
    import threading
    import time
    from pathlib import Path

    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(project, "init", "-q", "-b", "main")
    _git(project, "add", "app.py")
    _git(project, "commit", "-q", "-m", "inicio")
    worktree = managed_worktree_root(project) / "feature-x"
    _git(project, "worktree", "add", "-q", "-b", "feature-x", str(worktree))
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
    assert process.stdout is not None and process.stdin is not None
    reader = threading.Thread(
        target=lambda: [received.put(json.loads(line)) for line in process.stdout if line.strip()], daemon=True
    )
    reader.start()

    def call(message, timeout=60):
        process.stdin.write(json.dumps({"conversation_id": "c1", **message}) + "\n")
        process.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = received.get(timeout=0.5)
            except queue.Empty:
                continue
            if event.get("id") == message["id"]:
                return event
        raise AssertionError(f"sin respuesta a {message['type']}")

    try:
        process.stdin.write(json.dumps({"type": "hello", "id": "h"}) + "\n")
        process.stdin.flush()
        started = time.monotonic()
        review = call({"type": "review.get", "id": "r1"})
        assert review["type"] == "review.snapshot", review
        assert review["review"]["git_available"], review["review"]["reason"]
        assert time.monotonic() - started < 15
        plan = call({"type": "review.worktree.remove", "id": "d1", "target": "feature-x"})["result"]
        done = call(
            {
                "type": "review.worktree.remove",
                "id": "d2",
                "target": "feature-x",
                "approval_id": plan["approval_id"],
                "confirmation_token": plan["confirmation_token"],
            }
        )
        assert done["type"] == "review.worktree.result" and done["result"]["status"] == "removed", done
        assert not worktree.exists()
    finally:
        process.stdin.close()
        process.wait(timeout=30)
        process.stdout.close()


def test_cancelled_owner_pending_cleanup_cannot_be_deleted(client, tmp_path):
    from dataclasses import replace

    _review(client)
    path = _add_worktree(tmp_path, "owner-stopping")
    runtime = client.engines["a"].agent_runtime
    job = runtime.create_job(
        kind="mission",
        objective="stopping",
        input_query="x",
        artifacts={
            "worktree": {"name": "owner-stopping"},
            "cancellation_cleanup_pending": {"owner": "foreign", "generation": 1},
        },
    )
    runtime.job_store.save(replace(job, status="cancelled"))
    row = next(row for row in _review(client)["worktrees"] if row["branch"] == "owner-stopping")
    assert row["removable"] is False
    assert client.call("review.worktree.remove", target="owner-stopping")[-1]["type"] == "error"
    assert path.exists()
