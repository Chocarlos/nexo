"""A09: cambiar de proyecto por HTTP mantiene engine, runtime, raiz y tick alineados."""

from __future__ import annotations

import json
import shutil
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.http_handlers.tick_worker import CoalescingTickWorker
from nexo.http_server import _NexoHTTPServer
from tests.http_test_utils import start_loopback_server


class _ProjectSwitchBase(unittest.TestCase):
    def setUp(self) -> None:
        base = Path(__file__).resolve().parents[1] / ".test_tmp" / f"proj-switch-{uuid4().hex}"
        self.base = base
        self.root_a = base / "a"
        self.root_b = base / "b"
        for root in (self.root_a, self.root_b):
            (root / ".git").mkdir(parents=True, exist_ok=True)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root_a), self.root_a)
        self._start_server()

    def _start_server(self) -> None:
        server, self.port = start_loopback_server(self.engine.agent_runtime, engine=self.engine)
        assert isinstance(server, _NexoHTTPServer)
        self.server = server
        worker = server.nexo_tick_worker
        assert worker is not None
        self.tick_worker = worker

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.base, ignore_errors=True)

    def _call(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"X-Nexo-Token": str(self.server.nexo_auth_token)}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _create_job(self, objective: str) -> str:
        status, body = self._call("POST", "/jobs", {"kind": "task", "objective": objective, "query": objective})
        self.assertEqual(status, 201, body)
        return str(body["job_id"])

    def _job_status(self, job_id: str) -> str:
        status, body = self._call("GET", f"/jobs/{job_id}")
        self.assertEqual(status, 200, body)
        return str(body["status"])

    def _assert_tick_processes_current_job(self, objective: str, expected_root: Path) -> None:
        """Crea un job por HTTP y exige que POST /tick ejecute tick() del runtime que lo posee."""
        job_id = self._create_job(objective)
        ticked: list[AgentRuntime] = []

        def spy(runtime_self, *args, **kwargs):
            ticked.append(runtime_self)
            return None  # solo observamos que runtime recibe el tick; no ejecutamos el job

        with patch.object(AgentRuntime, "run_next", spy):
            status, body = self._call("POST", "/tick", {})
        self.assertIn(status, (200, 202), body)
        owners = [rt for rt in ticked if any(j.job_id == job_id for j in rt.list_jobs())]
        self.assertTrue(owners, "POST /tick no ejecuto run_next() del runtime que posee el job")
        self.assertEqual(Path(str(owners[0].project_root)), expected_root)


class BaselineTickTests(_ProjectSwitchBase):
    def test_tick_processes_job_without_any_switch(self) -> None:
        self._assert_tick_processes_current_job("job en A sin cambio", self.root_a)


class WorkspaceOpenSwitchTests(_ProjectSwitchBase):
    def test_workspace_open_then_tick_processes_job_of_new_runtime(self) -> None:
        status, body = self._call("POST", "/workspace/open", {"path": str(self.root_b)})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["hot_reloaded"])
        self._assert_tick_processes_current_job("job en B", self.root_b)

    def test_failed_engine_build_leaves_state_a_intact(self) -> None:
        owner_before = (
            self.engine,
            self.engine.agent_runtime,
            self.tick_worker._tick,
        )
        with patch("nexo.core.ChatbotEngine._create_for_project", side_effect=RuntimeError("boom")):
            status, body = self._call("POST", "/workspace/open", {"path": str(self.root_b)})
        self.assertEqual(status, 400, body)
        _, diag = self._call("GET", "/diagnostics")
        self.assertEqual(diag["workspace"]["root"], str(self.root_a))
        self.assertEqual(owner_before[2], self.tick_worker._tick)
        self._assert_tick_processes_current_job("job en A tras fallo", self.root_a)
        job_runtime = self.engine.agent_runtime
        self.assertIs(job_runtime, owner_before[1])

    def test_tick_running_during_switch_does_not_swallow_new_runtime_tick(self) -> None:
        release = threading.Event()
        started = threading.Event()
        runtime_a = self.engine.agent_runtime
        original = runtime_a.tick

        def slow_tick():
            started.set()
            release.wait(10)
            return original()

        runtime_a.tick = slow_tick  # type: ignore[method-assign]
        self.tick_worker._tick = slow_tick
        try:
            status, body = self._call("POST", "/tick", {})
            self.assertEqual(status, 202, body)
            self.assertTrue(started.wait(5))
            status, body = self._call("POST", "/workspace/open", {"path": str(self.root_b), "force": True})
            self.assertEqual(status, 200, body)
            # El tick de A sigue en vuelo; el de B no debe fusionarse con el.
            self._assert_tick_processes_current_job("job en B con tick A activo", self.root_b)
        finally:
            release.set()


class ConversationProjectSwitchTests(_ProjectSwitchBase):
    def setUp(self) -> None:
        super().setUp()
        self.server.shutdown()
        self.server.server_close()
        self.engine = ChatbotEngine.create_for_conversation(
            conversation_id="switch-conv",
            data_root=self.base / "conv-data",
            primary_working_directory=self.root_a,
            open_as_project=True,
            resume_jobs=False,
        )
        self._start_server()
        status, body = self._call("POST", "/conversation/permission", {"mode": "automatic", "warning_accepted": True})
        self.assertEqual(status, 200, body)
        _, diag = self._call("GET", "/diagnostics")
        self.root_a_seen = Path(diag["workspace"]["root"])

    def test_conversation_project_aligns_runtime_root_and_tick(self) -> None:
        status, body = self._call("POST", "/conversation/project", {"path": str(self.root_b)})
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("executed"), body)
        _, diag = self._call("GET", "/diagnostics")
        self.assertEqual(Path(diag["workspace"]["root"]), self.root_b.resolve())
        self._assert_tick_processes_current_job("job en B por conversation/project", self.root_b)

    def test_generic_tool_route_open_as_project_aligns_runtime_root_and_tick(self) -> None:
        # POST /tools/open_as_project/run ejecuta la misma tool que /conversation/project.
        status, body = self._call("POST", "/tools/open_as_project/run", {"args": {"path": str(self.root_b)}})
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("executed"), body)
        _, diag = self._call("GET", "/diagnostics")
        self.assertEqual(Path(diag["workspace"]["root"]), self.root_b.resolve())
        self._assert_tick_processes_current_job("job en B por /tools/open_as_project/run", self.root_b)

    def test_conversation_project_failure_keeps_state_a(self) -> None:
        scope_before = self.engine.conversation_scope
        runtime_before = self.engine.agent_runtime
        with patch.object(ChatbotEngine, "_create_for_conversation_scope", side_effect=RuntimeError("boom")):
            _, body = self._call("POST", "/conversation/project", {"path": str(self.root_b)})
        self.assertFalse(body.get("executed", False), body)
        _, diag = self._call("GET", "/diagnostics")
        self.assertEqual(Path(diag["workspace"]["root"]), self.root_a_seen)
        self.assertIs(self.engine.agent_runtime, runtime_before)
        self.assertEqual(self.engine.conversation_scope, scope_before)
        store = self.engine.conversation_scope_store
        assert store is not None and scope_before is not None
        persisted = store.load(scope_before.conversation_id)
        assert persisted is not None
        self.assertEqual(persisted.primary_working_directory, scope_before.primary_working_directory)
        self.assertEqual(persisted.active_working_directories, scope_before.active_working_directories)
        self.assertEqual(persisted.permission_mode, scope_before.permission_mode)
        self._assert_tick_processes_current_job("job en A tras fallo", self.root_a.resolve())


class TickWorkerRebindTests(unittest.TestCase):
    def test_rebind_does_not_coalesce_with_running_tick_of_old_runtime(self) -> None:
        release = threading.Event()
        calls: list[str] = []

        def tick_a() -> str:
            calls.append("a")
            release.wait(10)
            return "A"

        def tick_b() -> str:
            calls.append("b")
            return "B"

        worker = CoalescingTickWorker(tick_a)
        try:
            self.assertEqual(worker.request(0.05), (False, None))
            worker.rebind(tick_b)
            self.assertEqual(worker.request(5.0), (True, "B"))
            self.assertEqual(calls, ["a", "b"])
        finally:
            release.set()
            worker.close()

    def test_rebind_to_same_tick_keeps_coalescing_with_running_tick(self) -> None:
        release = threading.Event()
        calls: list[str] = []

        class _Runtime:
            def tick(self) -> str:
                calls.append("a")
                release.wait(10)
                return "A"

        runtime = _Runtime()
        worker = CoalescingTickWorker(runtime.tick)
        try:
            self.assertEqual(worker.request(0.05), (False, None))
            worker.rebind(runtime.tick)  # bound method nuevo, mismo runtime
            self.assertEqual(worker.request(0.05), (False, None))
            self.assertEqual(calls, ["a"])  # se fusiono con el tick en curso
            release.set()
            self.assertEqual(worker.request(5.0), (True, "A"))
        finally:
            release.set()
            worker.close()

    def test_close_waits_for_ticks_started_before_rebind(self) -> None:
        release = threading.Event()
        worker = CoalescingTickWorker(lambda: release.wait(10))
        worker.request(0.05)
        worker.rebind(lambda: "B")
        with self.assertLogs("nexo.http_handlers.tick_worker", level="WARNING"):
            self.assertFalse(worker.close(0.05))
        release.set()


class DaemonFollowsActiveEngineTests(unittest.TestCase):
    def test_daemon_ticks_engine_adopted_by_http_server_not_the_initial_one(self) -> None:
        from types import SimpleNamespace

        from nexo.cli import _ActiveEngineProxy, _start_daemon_thread

        class FakeEngine:
            def __init__(self, name: str, seen: list[str], done: threading.Event) -> None:
                self.name, self._seen, self._done = name, seen, done

            def background_tick(self) -> None:
                self._seen.append(self.name)
                self._done.set()

        seen: list[str] = []
        done = threading.Event()
        engine_a = FakeEngine("A", seen, done)
        engine_b = FakeEngine("B", seen, done)
        server = SimpleNamespace(nexo_engine_owner=SimpleNamespace(engine=engine_a))
        stop = threading.Event()
        proxy = _ActiveEngineProxy(engine_a, lambda: server)
        server.nexo_engine_owner.engine = engine_b  # workspace/open adopto B antes del primer tick
        thread = _start_daemon_thread(proxy, 60, stop)  # type: ignore[arg-type]
        try:
            self.assertTrue(done.wait(5))
        finally:
            stop.set()
            thread.join(5)
        self.assertEqual(seen, ["B"])


if __name__ == "__main__":
    unittest.main()
