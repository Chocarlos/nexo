from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from nexo.cli import main
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScopeStore
from nexo.core import ChatbotEngine
from nexo.inventory import ProjectInventory
from nexo.jobs import AgentJob
from nexo.project_context import ProjectContextManager
from nexo.runtime.storage import JobStore


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    workspace, data_home = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    monkeypatch.setenv("NEXO_WORKSPACE", str(workspace))
    monkeypatch.setenv("NEXO_DATA_HOME", str(data_home))
    monkeypatch.delenv("NEXO_DATA_DIR", raising=False)
    monkeypatch.delenv("CHATBOT_DATA_DIR", raising=False)

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("status intento construir el engine, refrescar el inventario o usar la red")

    monkeypatch.setattr(ChatbotEngine, "__init__", unexpected)
    monkeypatch.setattr(ProjectInventory, "refresh", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    return workspace, data_home


@pytest.mark.parametrize("conversation", [False, True])
def test_status_cli_reads_the_existing_job_store(
    isolated: tuple[Path, Path], capsys: pytest.CaptureFixture[str], conversation: bool
) -> None:
    workspace, data_home = isolated
    (workspace / ".chatbot_data").mkdir()
    project = ProjectContextManager.from_project_path(workspace, ".chatbot_data")
    runtime_dir = project.profile.data_dir
    expected_root = workspace
    if conversation:
        # Un job ajeno al scope de cli-default no debe aparecer en status.
        JobStore.for_data_dir(runtime_dir).create(AgentJob.create(kind="task", objective="otro", input_query="otro"))
        store = ConversationScopeStore(data_home)
        scope = store.create(CLI_CONVERSATION_ID)
        runtime_dir = store.conversation_dir(scope.conversation_id) / "runtime"
        expected_root = scope.scratch_directory
    jobs = JobStore.for_data_dir(runtime_dir)
    job = jobs.create(AgentJob.create(kind="task", objective="trabajo persistido", input_query="trabajo"))
    previous = {path: path.read_bytes() for path in runtime_dir.rglob("*") if path.is_file()}

    with pytest.raises(SystemExit) as result:
        main(["status", "--json"])
    assert result.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["conversation_id"] == (CLI_CONVERSATION_ID if conversation else None)
    assert payload["workspace"] == str(expected_root)
    assert payload["queued_count"] == 1
    assert payload["active_job_id"] == job.job_id
    assert payload["active_status"] == "queued"
    assert {path: path.read_bytes() for path in runtime_dir.rglob("*") if path.is_file()} == previous


def test_status_cli_fresh_workspace_creates_no_storage(
    isolated: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    workspace, data_home = isolated
    with pytest.raises(SystemExit) as result:
        main(["status"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "en_cola=0" in output and "Modelo" in output
    assert not list(workspace.iterdir())
    assert not data_home.exists()


def test_fresh_status_does_not_import_executor_or_engine(isolated: tuple[Path, Path]) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from nexo.cli import main

try:
    main(["status", "--json"])
except SystemExit as exc:
    assert exc.code == 0
assert "nexo.core" not in sys.modules
assert "nexo.runtime.execution" not in sys.modules

import nexo.runtime as runtime
from nexo.runtime.state import RuntimeSnapshot
assert "JobExecutor" in dir(runtime)
assert runtime.RuntimeSnapshot is RuntimeSnapshot
from nexo.runtime.execution import JobExecutor
assert runtime.JobExecutor is JobExecutor
""",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["queued_count"] == 0
