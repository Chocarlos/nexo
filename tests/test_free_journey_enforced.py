"""Recorrido de un usuario Free con NEXO_LICENSE_ENFORCEMENT=1 (C4).

El journey demuestra valor real del plan Free con enforcement activo y sin
licencia local: HTTP local, consola basica, worktrees, registro de repos al
arrancar, chat con parche aprobado sobre el workspace real, y la lista
normativa no-gate intacta (chat, parches, misiones basicas, modelos locales,
CLI, HTTP local, consola basica, MCP, worktrees, xhigh, embeddings, TUI, RAG).
Los dos gates v1 (cloud_profiles, advanced_reports) si cierran con claridad.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from nexo.core import ChatbotEngine
from tests.http_test_utils import start_loopback_server

ALWAYS_FREE_FEATURES = (
    "cli",
    "local_http",
    "local_app_basic",
    "local_models",
    "persistent_missions_basic",
)
CLOUD_GATED_FEATURES = ("cloud_profiles", "advanced_reports", "local_app_full")
# Dimensiones de la lista normativa no-gate del roadmap comercial: ninguna debe
# aparecer como feature o limite en los entitlements; si algun dia se agrega,
# este test obliga a revisar la lista normativa antes de gatear.
NEVER_GATED_DIMS = ("chat", "patches", "mcp", "worktrees", "xhigh", "embeddings", "tui", "rag", "memoria")


def test_free_entitlements_keep_no_gate_list_intact(tmp_path: Path, monkeypatch) -> None:
    from nexo.contracts import ReasoningEffort
    from nexo.licensing import LICENSE_ENFORCEMENT_ENV, LICENSE_FILE_ENV, LicenseGate

    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    monkeypatch.setenv(LICENSE_FILE_ENV, str(tmp_path / "sin-licencia.json"))

    gate = LicenseGate()
    payload = gate.status_payload()
    assert payload["edition"] == "free"
    assert payload["license_type"] == "free"
    assert payload["enforcement"]["mode"] == "enforced"

    entitlements = payload["entitlements"]
    features = entitlements["features"]
    for feature in ALWAYS_FREE_FEATURES:
        assert features.get(feature) is True, feature
        assert gate.check_feature(feature) == (True, "")
    for feature in CLOUD_GATED_FEATURES:
        allowed, reason = gate.check_feature(feature)
        assert not allowed and feature in reason
    for dim in NEVER_GATED_DIMS:
        assert dim not in features, f"{dim} pertenece a la lista no-gate del roadmap"
        assert dim not in entitlements["limits"], f"{dim} no puede tener limite comercial"

    assert ReasoningEffort("xhigh") is ReasoningEffort.XHIGH
    assert gate.limit_value("max_active_repositories") == 1
    assert gate.limit_value("max_parallel_missions") == 1


class TestFreeJourneyLocalHttp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.env_patcher = patch.dict(
            os.environ,
            {"NEXO_LICENSE_ENFORCEMENT": "1", "NEXO_LICENSE_FILE": str(self.root / "sin-licencia.json")},
        )
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

        from nexo.agent_runtime import AgentRuntime
        from nexo.models import ModelProfile, ModelRegistry

        self.runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.root / ".nexo")
        self.engine = ChatbotEngine.create_for_conversation(
            conversation_id="free-journey",
            data_root=self.root / "data",
            primary_working_directory=self.root,
            open_as_project=True,
        )
        # Un perfil cloud visible para ejercitar el gate real de cloud_profiles.
        self.engine.model_registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="local"),
            local_fast=ModelProfile(provider="ollama", model="local"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible_cloud",
                model="cloud",
                base_url="https://api.example.com/v1",
                api_key_env="NEXO_TEST_CLOUD_KEY",
            ),
        )
        self.auth_token = "test-token"
        self.server, self.port = start_loopback_server(self.runtime, engine=self.engine, auth_token=self.auth_token)
        self.addCleanup(self._shutdown)

    def _shutdown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()

    def _get(self, path: str) -> tuple[int, str | bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method="GET")
        req.add_header("Authorization", f"Bearer {self.auth_token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _post(self, path: str, payload: dict) -> tuple[int, str | bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
        req.add_header("Authorization", f"Bearer {self.auth_token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_http_local_console_and_honest_gates(self) -> None:
        # HTTP local y consola basica: vivos para Free enforced.
        self.assertEqual(self._get("/health")[0], 200)
        self.assertEqual(self._get("/capabilities")[0], 200)

        status, body = self._get("/license/status")
        self.assertEqual(status, 200)
        license_payload = json.loads(body.decode("utf-8"))
        self.assertEqual(license_payload["edition"], "free")
        self.assertEqual(license_payload["enforcement"]["mode"], "enforced")

        # El arranque (forma bridge) dejo registrado el repo del proyecto (C3).
        status, body = self._get("/repos/active")
        self.assertEqual(status, 200)
        self.assertIn(str(self.root), json.loads(body.decode("utf-8"))["active_repos"])

        # Worktrees: lectura disponible para Free.
        self.assertEqual(self._get("/worktrees")[0], 200)

        # Consola basica: la vista Free conserva sus secciones; solo los
        # reportes avanzados se retiran con razon visible.
        status, body = self._get("/dashboard/data")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        for key in ("runtime_health", "kpi_cards", "active_mission", "pending_approvals"):
            self.assertIn(key, data)
        for key in ("run_tree", "code_graph", "files_risk", "tests", "reports"):
            self.assertNotIn(key, data)
        self.assertFalse(data["advanced_reports"]["available"])
        self.assertIn("advanced_reports", data["advanced_reports"]["reason"])

        # Gates honestos: 403 claros en los endpoints de reportes avanzados.
        self.assertEqual(self._get("/dashboard/run-tree")[0], 403)
        self.assertEqual(self._get("/dashboard/observability")[0], 403)
        status, body = self._get("/dashboard")
        self.assertEqual(status, 403)
        self.assertIn("Feature requerido: advanced_reports", body.decode("utf-8"))

        # cloud_profiles: cambiar a un perfil cloud se rechaza por licencia.
        status, body = self._post("/models/switch", {"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        switch = json.loads(body.decode("utf-8"))
        self.assertFalse(switch["switched"])
        self.assertIn("cloud_profiles", switch["reason"])


def test_free_journey_chat_and_patch_applies_with_local_model(mock_engine, monkeypatch) -> None:
    """Chat + parches: un turno Free genera un parche, se aprueba y se aplica."""
    from nexo.bridge import protocol
    from nexo.bridge.session import BridgeSession
    from nexo.contracts import TaskRuntimeState
    from nexo.licensing import LICENSE_ENFORCEMENT_ENV
    from nexo.patcher import PendingPatch, ProposedFileChange
    from nexo.response_cycle import ResponseCycleResult
    from nexo.validator import ValidationResult

    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")

    workspace = Path(mock_engine.project_context.profile.root_path)
    target = workspace / "example.py"
    original = target.read_text(encoding="utf-8")

    pending = PendingPatch(
        changes=(ProposedFileChange(path="example.py", content="print('corregido')\n", language="python"),),
        confirmation_policy="confirm",
    )
    cycle_result = ResponseCycleResult(
        response="Patch listo para revision.",
        prompt_tokens=0,
        nodes=("router", "review"),
        validation=ValidationResult(status="PASS"),
        pending_patch=pending,
        pipeline_run=None,
        last_task_state=TaskRuntimeState(status="running", current_step="review", loop_iteration=0),
        last_model_alias_used="local_default",
        model_notice="",
    )

    emitted: list[dict] = []
    session = BridgeSession(mock_engine, emitted.append)
    try:
        with (
            patch.object(mock_engine, "_run_agentic_prepass", return_value=None),
            patch.object(mock_engine.response_cycle, "build_retrieval_context", return_value=None),
            patch.object(mock_engine.response_cycle, "run", return_value=cycle_result),
        ):
            session.handle(
                {"conversation_id": session.conversation_id, "type": "chat", "id": 1, "text": "corrige example.py"}
            )
            session.wait(10)
            assert session._worker is None

        approvals = [event for event in emitted if event["type"] == protocol.EVT_APPROVAL]
        assert len(approvals) == 1
        assert approvals[0]["kind"] == "patch"

        session.handle(
            {"conversation_id": session.conversation_id, "type": "approve", "id": 2, "turn_id": approvals[0]["turn_id"]}
        )
        session.wait(10)
        assert session._worker is None
    finally:
        shutdown = getattr(session, "handle", None)
        if callable(shutdown):
            session.handle({"conversation_id": session.conversation_id, "type": "shutdown", "id": 99})

    assert target.read_text(encoding="utf-8") != original
    assert "corregido" in target.read_text(encoding="utf-8")
