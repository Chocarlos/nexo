"""NEXO-sv7.1 / A2b: una herramienta nativa bloqueada por ``ask`` deja un pendiente aprobable.

Engine real, ``BridgeMultiplexer`` real y proveedor guionizado, en un directorio temporal y sin red.
Antes el bloqueo fallaba cerrado pero sin pendiente: 0 eventos ``approval``, ``approval.list`` vacio y
``turn.end`` ok. Ahora el job del turno queda en ``awaiting_approval`` con la accion registrada y aprobar
ejecuta EXACTAMENTE esa llamada, una vez, sin invocar al decider generico.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import patch

import pytest

from nexo import file_mutation
from nexo.bridge.leased_engines import LeasedEngineFactory
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.execution_capabilities import capability_scope
from nexo.llm_providers.base import ToolCall
from nexo.native_tool_state import BlockedNativeCall
from nexo.runtime import native_tool_approval
from nexo.skills.execution import ENFORCEMENT_ENV
from nexo.skills.state import SkillStateStore
from tests.fake_model_providers import FakeOllamaProvider
from tests.test_headless_turn import DIFF, EDIT_OBJECTIVE, _Harness, _project

ORIGINAL = "def add(a, b):\n    return a - b\n"
PATCHED = "def add(a, b):\n    return a + b\n"
GENERATE_CALLS: list[str] = []


class _CountingProvider(FakeOllamaProvider):
    def generate(self, request: Any) -> Any:
        GENERATE_CALLS.append(str(request.alias))
        return super().generate(request)


def _edit_script(path: str = "calc.py", diff: str = DIFF) -> tuple[tuple[ToolCall, ...], ...]:
    call = ToolCall(id="c1", name="apply_file_diff", arguments=json.dumps({"path": path, "diff": diff}))
    return ((call,), ())


def _wait(predicate: Any, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "La prueba no alcanzo el estado esperado"
        time.sleep(0.01)


@pytest.fixture(autouse=True)
def _offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "0")
    monkeypatch.setenv("NEXO_LICENSE_ENFORCEMENT", "0")
    monkeypatch.setenv("NEXO_LICENSE_FILE", str(tmp_path / "license.json"))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)
    GENERATE_CALLS.clear()
    connections: list[str] = []

    def no_network(*args: Any, **kwargs: Any) -> Any:
        connections.append("network")
        raise AssertionError("La prueba no permite red")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    yield
    assert connections == []


class _Rig:
    """Engine real + bridge real sobre una conversacion ``a`` en modo ask."""

    def __init__(self, base: Path, *, scripts: tuple[Any, ...] | None = None, conductor: bool = False) -> None:
        self.store = ConversationScopeStore(base / "data")
        if (base / "proyecto").exists():
            self.root = base / "proyecto"
            self.scope = self.store.load("a")
        else:
            self.root = _project(base)
            self.scope = self.store.create("a").open_as_project(self.root, data_root=self.store.data_root)
            self.store.save(self.scope)
        assert self.scope.permission_mode is PermissionMode.ASK
        self.engine = _Harness(scripts if scripts is not None else _edit_script(), "Hecho.", _CountingProvider)(
            self.scope, self.store
        )
        models = tuple(profile.model for profile in self.engine.model_registry.iter_profiles())
        self._models = patch.object(self.engine.client, "list_models", return_value=models)
        self._models.start()
        self.engine.mode = "depuracion"
        self.events: list[dict[str, Any]] = []
        self.mux = BridgeMultiplexer(
            LeasedEngineFactory(lambda _: self.engine, self.store.data_root),
            self.events.append,
            initial_conversation_id="a",
            runtime_approvals=DurableRuntimeApprovalAdapter(),
            mission_conductor_default=conductor,
        )
        self.mux.handle({"type": "hello"})

    @property
    def target(self) -> Path:
        return self.root / "calc.py"

    def text(self) -> str:
        return self.target.read_text(encoding="utf-8").replace("\r\n", "\n")

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event.get("type") == kind]

    def send(self, request: dict[str, Any]) -> None:
        self.mux.handle({"conversation_id": "a", **request})

    def turn(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        before = len(self.of_type("turn.end"))
        self.send(request)
        _wait(lambda: len(self.of_type("turn.end")) > before)
        self.mux.wait(10)
        return self.of_type("turn.end")

    def ask_edit(self) -> dict[str, Any]:
        """Pide la edicion: devuelve el evento ``approval`` que deja el bloqueo."""
        self.turn({"type": "chat", "text": EDIT_OBJECTIVE})
        approvals = self.of_type("approval")
        assert approvals, self.events
        return approvals[-1]

    def decide(self, kind: str, approval: dict[str, Any]) -> list[dict[str, Any]]:
        request = {"type": kind, "turn_id": approval["turn_id"]}
        if approval.get("job_id"):
            request["job_id"] = approval["job_id"]
        else:
            # El contrato permite omitir job_id en approval; la bandeja es la fuente durable.
            [pending] = [item for item in self.listed() if item["source"] == "jobs"]
            assert self.engine.agent_runtime.job_store.get(pending["job_id"]).status == "awaiting_approval"
            # El bridge liga la decision al evento: no inventar un job_id que ese evento no anuncio.
        return self.turn(request)

    def decide_expecting_error(self, kind: str, approval: dict[str, Any]) -> dict[str, Any]:
        """Una decision sobre un pendiente ya resuelto no abre turno: el bridge responde con un error."""
        before = len(self.of_type("error"))
        self.send({"type": kind, "job_id": approval["job_id"], "turn_id": approval["turn_id"]})
        _wait(lambda: len(self.of_type("error")) > before)
        return self.of_type("error")[-1]

    def job(self, approval: dict[str, Any]) -> Any:
        return self.engine.agent_runtime.job_store.get(approval["job_id"])

    def listed(self) -> list[dict[str, Any]]:
        request_id = f"list-{len(self.events)}"
        self.send({"type": "approval.list", "id": request_id})
        _wait(lambda: any(e.get("id") == request_id for e in self.events))
        result = next(e for e in reversed(self.events) if e.get("id") == request_id)
        return list(result["items"])

    def close(self) -> None:
        self.mux.close()
        self._models.stop()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[_Rig]:
    instance = _Rig(tmp_path)
    try:
        yield instance
    finally:
        instance.close()


def test_el_bloqueo_deja_un_pendiente_aprobable_visible_en_el_bridge(rig: _Rig) -> None:
    approval = rig.ask_edit()

    assert approval["kind"] == "action" and approval["job_id"]
    assert "calc.py" in approval["summary"] and approval["confirm_strict"] is False
    assert rig.of_type("turn.end")[-1]["status"] == "awaiting_approval"  # antes: ok
    assert rig.of_type("turn.outcome")[-1]["outcome"] == "needs_input"
    assert rig.text() == ORIGINAL  # fallar cerrado: nada se escribio
    job = rig.job(approval)
    assert job.status == "awaiting_approval" and job.requires_approval
    assert job.artifacts["pending_action"]["action_type"] == "apply_file_diff"
    [action] = job.artifacts["actions"]
    assert action["status"] == "awaiting_approval" and action["args"]["path"] == "calc.py"
    assert job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "pending"
    items = rig.listed()  # antes: approval.list == []
    assert [item["job_id"] for item in items if item["source"] == "jobs"] == [approval["job_id"]]


def test_aprobar_ejecuta_la_llamada_registrada_una_vez_y_no_invoca_al_decider(rig: _Rig) -> None:
    approval = rig.ask_edit()
    calls_before = len(GENERATE_CALLS)

    rig.decide("approve", approval)

    assert rig.text() == PATCHED
    job = rig.job(approval)
    assert job.status == "completed"
    assert job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "consumed"
    assert "Diff aplicado" in job.final_result
    assert rig.of_type("turn.end")[-1]["status"] == "ok"
    assert rig.of_type("turn.outcome")[-1]["outcome"] == "ok"
    assert "Diff aplicado" in rig.of_type("message")[-1]["text"]
    assert len(GENERATE_CALLS) == calls_before  # el decider generico no se invoco
    assert rig.listed() == []


def test_multi_edit_runs_through_the_durable_native_approval(tmp_path: Path) -> None:
    call = ToolCall(
        id="multi",
        name="multi_edit_file",
        arguments=json.dumps(
            {
                "path": "calc.py",
                "edits": [{"search": "return a - b", "replace": "return a + b"}],
                "expected_sha256": sha256(ORIGINAL.encode()).hexdigest(),
            }
        ),
    )
    rig = _Rig(tmp_path, scripts=((call,), ()))
    try:
        rig.target.write_bytes(ORIGINAL.encode())
        approval = rig.ask_edit()
        assert rig.job(approval).artifacts["pending_action"]["action_type"] == "multi_edit_file"
        assert rig.text() == ORIGINAL
        rig.decide("approve", approval)
        assert rig.job(approval).status == "completed", (
            rig.job(approval).final_result,
            rig.job(approval).artifacts.get("actions"),
        )
        assert rig.text() == PATCHED
    finally:
        rig.close()


def test_replay_de_la_decision_no_reejecuta_ni_cruza_con_otro_pendiente(rig: _Rig) -> None:
    approval = rig.ask_edit()
    rig.decide("approve", approval)
    assert rig.text() == PATCHED
    rig.target.write_text(ORIGINAL, encoding="utf-8")  # si el replay reejecutara, volveria a escribir

    rig.decide_expecting_error("approve", approval)

    assert rig.text() == ORIGINAL
    assert rig.job(approval).status == "completed"
    assert len(rig.of_type("approval")) == 1


def test_rechazar_descarta_y_deja_el_archivo_intacto(rig: _Rig) -> None:
    approval = rig.ask_edit()

    rig.decide("reject", approval)

    assert rig.text() == ORIGINAL
    job = rig.job(approval)
    assert job.status == "blocked"
    assert job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "rejected"
    assert rig.listed() == []
    rig.decide_expecting_error("approve", approval)  # una decision posterior no resucita la solicitud
    assert rig.text() == ORIGINAL
    assert rig.job(approval).status == "blocked"


@pytest.mark.parametrize("restore_mtime", [False, True])
def test_un_archivo_modificado_entre_medias_invalida_la_solicitud(rig: _Rig, restore_mtime: bool) -> None:
    runtime = rig.engine.agent_runtime
    read_locks: list[Any] = []
    release = runtime._release_workspace_locks

    def observe_release(job: Any) -> Any:
        read_locks.extend(lock for lock in runtime.workspace_locks.list_locks() if lock.owner_job_id == job.job_id)
        return release(job)

    with patch.object(runtime, "_release_workspace_locks", side_effect=observe_release):
        approval = rig.ask_edit()
    assert read_locks and all(lock.mode == "read" for lock in read_locks)
    assert not any(lock.owner_job_id == approval["job_id"] for lock in runtime.workspace_locks.list_locks())
    stat = rig.target.stat()
    swapped = "def add(a, b):\n    return a * b\n"  # mismo tamano que el original
    assert len(swapped) == len(ORIGINAL)
    rig.target.write_text(swapped, encoding="utf-8")
    if restore_mtime:
        os.utime(rig.target, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    rig.decide("approve", approval)

    assert rig.text() == swapped  # la llamada aprobada NO se aplico sobre contenido distinto
    job = rig.job(approval)
    assert job.status == "blocked"
    marker = job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]
    assert marker["status"] == "invalidated" and "archivo" in marker["reason"].lower()
    assert not job.artifacts.get("approval_grants")


def test_un_write_lock_ajeno_sigue_bloqueando_la_escritura_aprobada(rig: _Rig) -> None:
    approval = rig.ask_edit()
    locks = rig.engine.tool_registry.file_mutation_service.workspace_locks
    fence = locks.acquire(job_id="job-ajeno", targets=("calc.py",), mode="write")
    assert fence.ok
    try:
        rig.decide("approve", approval)

        job = rig.job(approval)
        assert rig.text() == ORIGINAL and job.status == "blocked"
        [action] = job.artifacts["actions"]
        assert action["result"]["blocked_reason"] == "workspace_locked"
        assert any(lock.owner_job_id == "job-ajeno" for lock in locks.list_locks())
    finally:
        locks.release_job("job-ajeno", lock_result=fence)


def test_un_cambio_de_modo_de_permisos_invalida_la_solicitud(rig: _Rig) -> None:
    approval = rig.ask_edit()
    rig.store.save(rig.store.load("a").with_permission_mode(PermissionMode.ACCEPT_EDITS))

    rig.decide("approve", approval)

    assert rig.text() == ORIGINAL
    marker = rig.job(approval).artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]
    assert marker["status"] == "invalidated" and "permisos" in marker["reason"].lower()


def test_argumentos_alterados_en_el_job_invalidan_la_solicitud(rig: _Rig) -> None:
    approval = rig.ask_edit()
    store = rig.engine.agent_runtime.job_store
    job = store.get(approval["job_id"])
    artifacts = dict(job.artifacts)
    tampered = dict(artifacts["actions"][0])
    tampered["args"] = {**tampered["args"], "path": "otro.py"}
    artifacts["actions"] = [tampered]
    store.save(job.with_runtime_payload(artifacts=artifacts))

    executor = rig.engine.agent_runtime.executor.action_executor
    with patch.object(executor, "execute", wraps=executor.execute) as execute:
        rig.decide("approve", approval)
    execute.assert_not_called()  # identidad antes incluso del preview de ActionExecutor

    assert rig.text() == ORIGINAL
    marker = rig.job(approval).artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]
    assert marker["status"] == "invalidated" and "argumentos" in marker["reason"].lower()


def test_tras_un_reinicio_el_pendiente_sigue_y_solo_se_ejecuta_si_nada_cambio(tmp_path: Path) -> None:
    first = _Rig(tmp_path)
    try:
        approval = first.ask_edit()
    finally:
        first.close()
    second = _Rig(tmp_path, conductor=True)  # el hello crea la sesion y reemite el pendiente restaurado
    try:
        assert second.text() == ORIGINAL
        _wait(lambda: second.of_type("approval"))
        restored = second.of_type("approval")[-1]
        assert restored["kind"] == "action" and restored["turn_id"].startswith("recovery:")
        assert [item["job_id"] for item in second.listed() if item["source"] == "jobs"] == [approval["job_id"]]
        second.decide("approve", restored)
        assert second.text() == PATCHED
        assert second.job(approval).status == "completed"
    finally:
        second.close()


def test_tras_un_reinicio_un_cambio_de_archivo_sigue_invalidando(tmp_path: Path) -> None:
    first = _Rig(tmp_path)
    try:
        approval = first.ask_edit()
    finally:
        first.close()
    (tmp_path / "proyecto" / "calc.py").write_text("def add(a, b):\n    return a ** b\n", encoding="utf-8")
    second = _Rig(tmp_path, conductor=True)
    try:
        _wait(lambda: second.of_type("approval"))
        second.decide("approve", second.of_type("approval")[-1])
        assert "a ** b" in second.text()
        assert second.job(approval).artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "invalidated"
    finally:
        second.close()


def test_nada_se_ejecuta_sin_una_decision_humana(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, conductor=True)  # el conductor avanza trabajo de fondo: no debe tocar este pendiente
    try:
        approval = rig.ask_edit()
        for _ in range(3):
            rig.engine.agent_runtime.tick()
        time.sleep(0.6)
        assert rig.text() == ORIGINAL
        assert rig.job(approval).status == "awaiting_approval"
        assert rig.job(approval).artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "pending"
    finally:
        rig.close()


def test_tick_no_reclama_el_turno_mientras_se_registra_el_pendiente(rig: _Rig) -> None:
    runtime = rig.engine.agent_runtime
    build = native_tool_approval.build_pending
    observed: list[str] = []

    def during_registration(*args: Any, **kwargs: Any) -> Any:
        job = runtime.job_store.get(runtime.active_job_id)
        observed.append(job.status)
        assert job.status == "planning" and job.artifacts["foreground_turn"]
        assert runtime.run_next() is None
        assert runtime.job_store.get(job.job_id).status == "planning"
        return build(*args, **kwargs)

    with patch.object(native_tool_approval, "build_pending", side_effect=during_registration):
        approval = rig.ask_edit()
    assert observed == ["planning"] and rig.job(approval).status == "awaiting_approval"
    assert rig.text() == ORIGINAL


def test_la_via_directa_con_slash_approve_hace_lo_mismo(rig: _Rig) -> None:
    """El engine directo (sin bridge) usa /approve: el pendiente nace en el runtime compartido, no en la UI."""
    approval = rig.ask_edit()

    reply = rig.engine.process(f"/approve {approval['job_id']}")

    assert "completed" in reply
    assert rig.text() == PATCHED
    job = rig.job(approval)
    assert job.status == "completed" and job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "consumed"


def test_herramientas_sin_efectos_o_desconocidas_no_se_registran() -> None:
    for name in ("read_file", "list_dir", "web_fetch", "herramienta_inventada"):
        assert not native_tool_approval.supports(name)
    assert native_tool_approval.supports("apply_file_diff") and native_tool_approval.supports("run_command")
    call = BlockedNativeCall(call_id="x", name="read_file", arguments={"path": "a.py"})
    with pytest.raises(ValueError):
        native_tool_approval.build_pending(call, registry=None, conversation_id="a")


def test_un_corte_ambiguo_no_puede_reutilizar_la_aprobacion_con_resume(tmp_path: Path) -> None:
    """#0272: efecto real antes del corte; la misma decision nunca autoriza otro intento."""
    call = ToolCall(id="same", name="write_file", arguments=json.dumps({"path": "calc.py", "content": ORIGINAL}))
    instance = _Rig(tmp_path, scripts=((call,), ()))

    class Cut(BaseException):
        pass

    try:
        approval = instance.ask_edit()
        runtime = instance.engine.agent_runtime
        write = file_mutation.atomic_write_text
        write_rel = file_mutation._atomic_write_relative
        effects: list[str] = []

        def cut_after_effect(*args: Any, **kwargs: Any) -> None:
            durable = runtime.job_store.get(approval["job_id"])
            assert durable.artifacts["approval_grants"][0]["consumed"] is True
            assert durable.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "executing"
            write(*args, **kwargs)
            effects.append(str(args[0]))
            raise Cut

        def cut_after_rel_effect(*args: Any, **kwargs: Any) -> None:
            durable = runtime.job_store.get(approval["job_id"])
            assert durable.artifacts["approval_grants"][0]["consumed"] is True
            assert durable.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "executing"
            write_rel(*args, **kwargs)
            effects.append(str(args[1]))
            raise Cut

        with (
            patch("nexo.file_mutation.atomic_write_text", side_effect=cut_after_effect),
            patch("nexo.file_mutation._atomic_write_relative", side_effect=cut_after_rel_effect),
            pytest.raises(Cut),
        ):
            runtime.approve_job(approval["job_id"], confirmation_token=approval.get("confirmation_token", ""))
        job = instance.job(approval)
        assert job.artifacts["actions"][0]["status"] == "running" and len(effects) == 1
        lock = job.artifacts["runtime_lock"]
        runtime.job_store.release_runtime_lock(job.job_id, runtime.runtime_id, lock["generation"])
        recovered = runtime.run_next(job_id=job.job_id)
        assert recovered.status == "blocked"
        with pytest.raises(ValueError, match="nueva solicitud"):
            runtime.resume_job(job.job_id)
        assert runtime.run_next(job_id=job.job_id) is None
        assert instance.text() == ORIGINAL and len(effects) == 1
        assert not runtime.job_store.get(job.job_id).artifacts.get("pending_action")
    finally:
        instance.close()


def _approve_without_running(rig: _Rig, approval: dict[str, Any]) -> Any:
    with patch("nexo.runtime.approval_lifecycle.run_after_approval", side_effect=lambda _runtime, job: job):
        return rig.engine.agent_runtime.approve_job(
            approval["job_id"], confirmation_token=approval.get("confirmation_token", "")
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("expires_at", "2000-01-01T00:00:00Z"),
        ("job_id", "job-ajeno"),
        ("action_id", "act-ajena"),
        ("payload_digest", "0" * 64),
        ("consumed", True),
    ],
)
def test_un_grant_caducado_o_ajeno_no_llega_ni_al_preview(rig: _Rig, field: str, value: Any) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    job = _approve_without_running(rig, approval)
    artifacts = dict(job.artifacts)
    artifacts["approval_grants"] = [{**job.artifacts["approval_grants"][0], field: value}]
    runtime.job_store.save(job.with_runtime_payload(artifacts=artifacts))
    executor = runtime.executor.action_executor
    with patch.object(executor, "execute", wraps=executor.execute) as execute:
        settled = runtime.run_next(job_id=job.job_id)
    execute.assert_not_called()
    assert settled.status == "blocked" and rig.text() == ORIGINAL
    assert settled.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "invalidated"


@pytest.mark.parametrize(
    "field", ["job_id", "conversation_id", "call_id", "tool", "capability_mode", "skill_snapshots"]
)
def test_la_identidad_completa_del_intento_es_inmutable(rig: _Rig, field: str) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    job = runtime.job_store.get(approval["job_id"])
    marker = {**job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY], field: "alterado"}
    runtime.job_store.save(job.with_runtime_payload(artifacts={native_tool_approval.NATIVE_APPROVAL_KEY: marker}))
    rig.decide("approve", approval)
    assert rig.text() == ORIGINAL and rig.job(approval).status == "blocked"


@pytest.mark.parametrize("unexpected", [False, True])
def test_el_fallo_del_executor_no_revive_el_grant_ni_invoca_decider(rig: _Rig, unexpected: bool) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    before = len(GENERATE_CALLS)
    if unexpected:
        with patch.object(runtime.executor, "_invoke_action", side_effect=RuntimeError("fallo inesperado")):
            rig.decide("approve", approval)
    else:
        with (
            patch("nexo.file_mutation.atomic_write_text", side_effect=OSError("disco no disponible")),
            patch("nexo.file_mutation._atomic_write_relative", side_effect=OSError("disco no disponible")),
        ):
            rig.decide("approve", approval)
    job = rig.job(approval)
    assert job.status == ("failed" if unexpected else "blocked") and rig.text() == ORIGINAL
    assert len(GENERATE_CALLS) == before
    assert rig.of_type("turn.end")[-1]["status"] == ("error" if unexpected else "ok")
    assert rig.of_type("turn.outcome")[-1]["outcome"] == "validation_blocked"
    assert not job.artifacts.get("pending_action")
    with pytest.raises(ValueError, match="nueva solicitud"):
        runtime.resume_job(job.job_id)


def test_un_error_inesperado_preserva_el_consumo_durable(rig: _Rig) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    with patch.object(runtime.executor, "_invoke_action", side_effect=RuntimeError("corte inesperado")):
        job = runtime.approve_job(approval["job_id"])
    assert job.status == "failed" and rig.text() == ORIGINAL
    assert job.artifacts["approval_grants"][0]["consumed"] is True
    assert job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "executing"
    with pytest.raises(ValueError, match="nueva solicitud"):
        runtime.resume_job(job.job_id)


def test_un_corte_tras_guardar_el_outcome_no_llama_al_decider(rig: _Rig) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime

    class Cut(BaseException):
        pass

    with patch.object(native_tool_approval, "finish", side_effect=Cut), pytest.raises(Cut):
        runtime.approve_job(approval["job_id"])
    job = rig.job(approval)
    lock = job.artifacts["runtime_lock"]
    runtime.job_store.release_runtime_lock(job.job_id, runtime.runtime_id, lock["generation"])
    calls = len(GENERATE_CALLS)
    recovered = runtime.run_next(job_id=job.job_id)
    assert recovered.status == "completed" and rig.text() == PATCHED
    assert len(GENERATE_CALLS) == calls


def test_un_lote_descarta_las_llamadas_posteriores_al_bloqueo(tmp_path: Path) -> None:
    read = ToolCall(id="read", name="read_file", arguments=json.dumps({"path": "calc.py"}))
    [edit] = _edit_script()[0]
    stale = ToolCall(id="stale", name="write_file", arguments=json.dumps({"path": "extra.txt", "content": "obsoleto"}))
    instance = _Rig(tmp_path, scripts=((read, edit, stale), ()))
    try:
        approval = instance.ask_edit()
        assert not (instance.root / "extra.txt").exists()
        calls = len(GENERATE_CALLS)
        instance.decide("approve", approval)
        assert instance.text() == PATCHED
        assert not (instance.root / "extra.txt").exists()
        assert len(GENERATE_CALLS) == calls
        assert len(instance.job(approval).artifacts["actions"]) == 1
    finally:
        instance.close()


def test_dos_decisiones_concurrentes_solo_ejecutan_una_vez(rig: _Rig) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    barrier = Barrier(2)

    def approve() -> str:
        barrier.wait(timeout=5)
        try:
            return str(runtime.approve_job(approval["job_id"]).status)
        except ValueError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: approve(), range(2)))
    assert sorted(results) == ["completed", "rejected"]
    assert rig.text() == PATCHED
    assert rig.job(approval).artifacts["executed_step_count"] == 1


def test_cancelar_revoca_el_pendiente_y_no_admite_aprobar_despues(rig: _Rig) -> None:
    approval = rig.ask_edit()
    runtime = rig.engine.agent_runtime
    runtime.cancel_job(approval["job_id"])
    assert rig.text() == ORIGINAL
    assert rig.job(approval).status == "cancelled"
    assert rig.listed() == []
    with pytest.raises(ValueError):
        runtime.approve_job(approval["job_id"])
    assert rig.text() == ORIGINAL


def test_solo_lectura_no_permite_registrar_una_aprobacion(rig: _Rig) -> None:
    call = BlockedNativeCall(call_id="readonly", name="write_file", arguments={"path": "calc.py", "content": "x"})
    with capability_scope("EXPLORE"), pytest.raises(ValueError, match="solo lectura"):
        native_tool_approval.build_pending(call, rig.engine.tool_registry, conversation_id="a")
    assert rig.text() == ORIGINAL and rig.listed() == []


def test_el_turno_review_no_pide_aprobacion_ni_ejecuta(rig: _Rig) -> None:
    rig.turn({"type": "chat", "text": EDIT_OBJECTIVE, "mission_mode": "REVIEW"})
    assert rig.text() == ORIGINAL
    assert rig.listed() == [] and rig.of_type("approval") == []


@pytest.mark.parametrize(
    "name,args",
    [
        ("run_command", {"command": "echo no-ejecutar"}),
        ("delete_path", {"path": "calc.py"}),
    ],
)
def test_web_taint_no_deja_un_pendiente_que_pueda_aprobarse(tmp_path: Path, name: str, args: dict[str, str]) -> None:
    web = ToolCall(
        id="web", name="docs_fetch", arguments=json.dumps({"url": "https://docs.python.org/3/library/json.html"})
    )
    call = ToolCall(id="effect", name=name, arguments=json.dumps(args))
    instance = _Rig(tmp_path, scripts=((web,), (call,), ()))
    try:
        instance.store.save(instance.store.load("a").with_network_access("docs"))
        runner = instance.engine.tool_registry.run_command_service
        with patch.object(runner, "run_command", side_effect=AssertionError("comando prohibido")) as run:
            instance.turn({"type": "chat", "text": EDIT_OBJECTIVE})
        run.assert_not_called()
        assert instance.text() == ORIGINAL and instance.listed() == []
        assert not instance.of_type("approval")
    finally:
        instance.close()


@pytest.mark.parametrize("change", ["scope", "skill_policy", "skill_revoked", "capabilities"])
def test_los_cambios_reales_de_scope_skills_y_capacidades_invalidan(
    rig: _Rig, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = rig.ask_edit()
    job = rig.job(approval)
    if change == "scope":
        extra = rig.root.parent / "extra"
        extra.mkdir()
        rig.store.save(rig.store.load("a").with_additional_working_directory(extra))
    elif change == "skill_policy":
        monkeypatch.setenv(ENFORCEMENT_ENV, "off")
    elif change == "skill_revoked":
        snapshots = job.artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["skill_snapshots"]
        ids = [skill for snapshot in snapshots for skill in snapshot["skill_ids"]]
        assert ids
        SkillStateStore(rig.root).set_enabled(ids[0], False)
    else:
        rig.engine.agent_runtime.job_store.save(job.with_runtime_payload(artifacts={"mission_mode": "AUTONOMOUS"}))
    rig.decide("approve", approval)
    assert rig.text() == ORIGINAL and rig.job(approval).status == "blocked"
    assert rig.job(approval).artifacts[native_tool_approval.NATIVE_APPROVAL_KEY]["status"] == "invalidated"


def test_una_decision_no_puede_cruzarse_con_otro_pendiente_o_conversacion(rig: _Rig) -> None:
    first = rig.ask_edit()
    rig.decide("reject", first)
    for provider in rig.engine.model_caller.providers.providers.values():
        provider._tool_script_index = 0
    second = rig.ask_edit()
    assert first["job_id"] != second["job_id"]
    rig.decide_expecting_error("approve", {**first, "turn_id": second["turn_id"]})
    rig.decide_expecting_error("approve", {**second, "turn_id": first["turn_id"]})
    with pytest.raises(ValueError, match="otra conversacion"):
        DurableRuntimeApprovalAdapter().resolve(
            rig.engine,
            rig.store.load("a"),
            decision="approve",
            conversation_id="b",
            turn_id=second["turn_id"],
            job_id=second["job_id"],
            token="",
            expected_fingerprint="0" * 64,
        )
    assert rig.text() == ORIGINAL
    rig.decide("approve", second)
    assert rig.text() == PATCHED


def test_otro_host_no_puede_aprobar_la_conversacion_arrendada(rig: _Rig) -> None:
    approval = rig.ask_edit()
    built: list[str] = []
    events: list[dict[str, Any]] = []
    other = BridgeMultiplexer(
        LeasedEngineFactory(lambda cid: built.append(cid), rig.store.data_root),
        events.append,
        initial_conversation_id="a",
        runtime_approvals=DurableRuntimeApprovalAdapter(),
    )
    try:
        other.handle(
            {"type": "approve", "conversation_id": "a", "turn_id": approval["turn_id"], "job_id": approval["job_id"]}
        )
        assert built == []
        assert any(event["type"] == "error" and "otra instancia" in event["message"] for event in events)
        assert rig.text() == ORIGINAL
        rig.decide("approve", approval)
        assert rig.text() == PATCHED and rig.job(approval).artifacts["executed_step_count"] == 1
    finally:
        other.close()


def test_la_aprobacion_estricta_restaurada_muestra_y_valida_el_token(tmp_path: Path) -> None:
    call = ToolCall(id="delete", name="delete_path", arguments=json.dumps({"path": "calc.py"}))
    first = _Rig(tmp_path, scripts=((call,), ()))
    try:
        approval = first.ask_edit()
    finally:
        first.close()
    second = _Rig(tmp_path, conductor=True)
    try:
        _wait(lambda: second.of_type("approval"))
        restored = second.of_type("approval")[-1]
        assert restored["confirm_strict"] is True
        assert restored["confirmation_token"] == approval["confirmation_token"]
        second.turn(
            {
                "type": "approve",
                "turn_id": restored["turn_id"],
                "job_id": restored["job_id"],
                "token": restored["confirmation_token"],
            }
        )
        assert not second.target.exists() and second.job(approval).status == "completed"
    finally:
        second.close()


@pytest.mark.parametrize("token", ["", "incorrecto"])
def test_una_herramienta_estricta_requiere_el_token_humano(tmp_path: Path, token: str) -> None:
    call = ToolCall(id="delete", name="delete_path", arguments=json.dumps({"path": "calc.py"}))
    instance = _Rig(tmp_path, scripts=((call,), ()))
    try:
        approval = instance.ask_edit()
        assert approval["confirm_strict"] is True
        runtime = instance.engine.agent_runtime
        with pytest.raises(ValueError, match="token"):
            runtime.approve_job(approval["job_id"], confirmation_token=token)
        assert instance.text() == ORIGINAL
        assert instance.job(approval).status == "awaiting_approval"
        instance.turn(
            {
                "type": "approve",
                "job_id": approval["job_id"],
                "turn_id": approval["turn_id"],
                "token": approval["confirmation_token"],
            }
        )
        assert not instance.target.exists()
        assert instance.job(approval).status == "completed"
    finally:
        instance.close()
