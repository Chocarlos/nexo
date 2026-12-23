"""Proyeccion de misiones (``missions_view``): escritor unico, en vivo y recuperable tras reiniciar."""

from __future__ import annotations

import threading
import time

import pytest

from nexo.autonomy import MissionController
from nexo.bridge.mission_projection import INDEX_FILE, MissionTracker
from nexo.bridge.session import BridgeSession
from nexo.conversation_scope import ConversationScopeStore
from nexo.core import ChatbotEngine
from nexo.event_bus import AgentEvent, EventBus
from nexo.intent_classifier import IntentClassification, IntentKind
from tests.test_bridge_graph import _Client
from tests.test_bridge_session import Collector, FakeEngine, _drive

INTENT = IntentClassification(kind=IntentKind.AUTONOMOUS_MISSION, confidence=1.0, mission_mode="BUILD")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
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


def _mission(client):
    result = client.call("mission.get")[-1]
    assert result["type"] == "mission.snapshot", result
    return result["mission"]


def test_live_projection_follows_the_real_mission_and_its_linked_job(client):
    assert _mission(client) is None
    engine = client.engines["a"]
    emitted: list[dict] = []
    tracker = MissionTracker(engine, "a", "t1", emitted.append)
    created: dict[str, str] = {}

    def executor(mission):
        job = engine.agent_runtime.create_job(
            kind="task",
            objective=mission.objective,
            input_query=mission.objective,
            artifacts={"mission_id": mission.mission_id},
        )
        created["job_id"] = job.job_id
        engine.event_bus.emit(AgentEvent(event_type="action_executed", source="test", job_id=job.job_id))
        # El evento cae dentro de la ventana de coalescencia: sale en la emision diferida.
        deadline = time.monotonic() + 3
        live = tracker.snapshot()
        while (live is None or live["job_id"] != job.job_id) and time.monotonic() < deadline:
            time.sleep(0.05)
            live = tracker.snapshot()
        assert live is not None and live["active"] and live["job_id"] == job.job_id
        assert live["phase"] == "executing" and live["status"] == "executing"
        return "Mision terminada"

    result = engine.mission_controller.run("Arreglar el modulo de pagos", INTENT, executor=executor)
    tracker.finish()
    snapshots = [event["mission"] for event in emitted if event["type"] == "mission.snapshot"]
    assert snapshots and all(item["mission_id"] == result.mission.mission_id for item in snapshots)
    phases = [item["phase"] for item in snapshots]
    assert "planning" in phases and "executing" in phases
    final = snapshots[-1]
    assert final["active"] is False and final["status"] == result.mission.status
    assert final["goal"] == "Arreglar el modulo de pagos" and final["mode"] == result.mission.mission_mode
    assert final["job_id"] == created["job_id"] and final["summary"]
    assert final["approvals_auto"] is None and final["cloud_sends"] is None  # el runtime no los registra
    assert all(set(step) == {"title", "detail", "state"} for step in final["steps"])
    assert final["tree"] and final["tree"][0]["depth"] == 0
    # mission.get la recupera de disco tal como termino.
    stored = _mission(client)
    assert stored["mission_id"] == result.mission.mission_id and stored["status"] == final["status"]
    assert stored["active"] is False
    index = ConversationScopeStore(engine.conversation_scope_store.data_root).conversation_dir("a") / INDEX_FILE
    assert index.is_file()


def test_a_mission_left_halfway_is_reported_as_interrupted(client):
    _mission(client)
    engine = client.engines["a"]
    emitted: list[dict] = []
    tracker = MissionTracker(engine, "a", "t1", emitted.append)
    mission = engine.mission_controller.create_mission("Mision que se corta", INTENT)
    assert emitted[-1]["mission"]["active"] is True
    tracker.finish()
    assert emitted[-1]["mission"]["status"] == "interrupted" and emitted[-1]["mission"]["active"] is False
    stored = _mission(client)
    assert stored["mission_id"] == mission.mission_id and stored["status"] == "interrupted"


def test_saves_from_other_threads_are_not_attributed_to_the_turn(client):
    _mission(client)
    engine = client.engines["a"]
    emitted: list[dict] = []
    tracker = MissionTracker(engine, "a", "t1", emitted.append)
    other = threading.Thread(target=lambda: engine.mission_controller.create_mission("Otra conversacion", INTENT))
    other.start()
    other.join(10)
    tracker.finish()
    assert emitted == [] and _mission(client) is None


def test_mission_get_rejects_unknown_fields(client):
    result = client.call("mission.get", job_id="../x")[-1]
    assert result["type"] == "error" and "no admitidos" in result["message"]


def test_session_publishes_mission_snapshots_before_turn_end(tmp_path):
    class MissionEngine(FakeEngine):
        def __init__(self) -> None:
            super().__init__(response="hecho")
            self.event_bus = EventBus()
            self.conversation_scope_store = ConversationScopeStore(tmp_path / "data")
            self.mission_controller = MissionController(data_dir=tmp_path / "data" / "project")

        def process(self, user_input, progress_callback=None, stream_callback=None, attachment_ids=()):
            return self.mission_controller.run(user_input, INTENT, executor=lambda mission: "hecho").rendered

    engine = MissionEngine()
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "Mision completa"})
    types = col.types()
    assert "mission.snapshot" in types
    assert types.index("mission.snapshot") < types.index("turn.end")
    last = col.of("mission.snapshot")[-1]["mission"]
    assert last["goal"] == "Mision completa" and last["active"] is False
    assert last["turn_id"] == col.of("turn.start")[0]["turn_id"]
    assert session.live_mission() is None


def test_real_stdio_sidecar_projects_an_autonomous_turn_and_recovers_it_after_restart(tmp_path):
    """Sidecar real con un Ollama local falso: snapshots vivos antes de turn.end y mission.get tras reiniciar."""

    import json
    import os
    import queue
    import subprocess
    import sys
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    class FakeOllama(BaseHTTPRequestHandler):
        def log_message(self, *args):
            del args

        def _json(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._json({"models": [{"name": "nexo-e2e:latest"}]} if self.path == "/api/tags" else {})

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            if self.path == "/api/show":
                self._json({"capabilities": ["completion"], "details": {"family": "e2e"}})
                return
            text = "Revise app.py: no hay errores que corregir."
            self._json(
                {
                    "model": "nexo-e2e:latest",
                    "message": {"role": "assistant", "content": text},
                    "response": text,
                    "done": True,
                }
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("def total(a, b):\n    return a + b\n", encoding="utf-8")
    models = tmp_path / "models.yaml"
    models.write_text(
        "model_selection:\n  mode: auto\n  default_backend: local_default\n  fallback_order:\n    - local_default\n"
        "local_default:\n  provider: ollama\n  model: nexo-e2e:latest\n  enabled: true\n",
        encoding="utf-8",
    )
    repo = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": str(repo),
        "NEXO_GRAPH_ENABLED": "0",
        "OLLAMA_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}",
        "OLLAMA_TIMEOUT_SECONDS": "5",
        "NEXO_MODELS_FILE": str(models),
        "NEXO_ALLOW_CLOUD_FALLBACK": "0",
        "NEXO_MODEL_PRIVACY_MODE": "local_first",
    }

    def run_sidecar(script):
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

        def until(predicate, timeout=180):
            seen, deadline = [], time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    event = received.get(timeout=0.5)
                except queue.Empty:
                    continue
                seen.append(event)
                if predicate(event):
                    return seen
            raise AssertionError([event["type"] for event in seen][-20:])

        def send(message):
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        try:
            send({"type": "hello", "id": "h"})
            until(lambda event: event["type"] == "ready")
            return script(send, until)
        finally:
            process.stdin.close()
            process.wait(timeout=60)
            process.stdout.close()

    def first_run(send, until):
        send(
            {
                "type": "chat",
                "id": "c",
                "conversation_id": "c1",
                "text": "Revisa app.py y corrige cualquier error",
                "mission_mode": "AUTONOMOUS",
            }
        )
        seen = until(lambda event: event["type"] == "turn.end")
        types = [event["type"] for event in seen]
        snapshots = [event["mission"] for event in seen if event["type"] == "mission.snapshot"]
        assert snapshots and types.index("mission.snapshot") < types.index("turn.end")
        assert len({item["phase"] for item in snapshots}) >= 3 and snapshots[0]["active"] is True
        final = snapshots[-1]
        assert final["active"] is False and final["job_id"] and final["steps"] and final["tree"]
        send({"type": "mission.get", "id": "g1", "conversation_id": "c1"})
        answer = until(lambda event: event.get("id") == "g1")[-1]
        assert answer["mission"]["mission_id"] == final["mission_id"] and answer["mission"]["status"] == final["status"]
        return final

    def second_run(send, until):
        send({"type": "mission.get", "id": "g2", "conversation_id": "c1"})
        return until(lambda event: event.get("id") == "g2")[-1]["mission"]

    try:
        final = run_sidecar(first_run)
        recovered = run_sidecar(second_run)
    finally:
        server.shutdown()
        server.server_close()
    assert recovered["mission_id"] == final["mission_id"] and recovered["status"] == final["status"]
