"""Pruebas completas de la malla entre conversaciones P8 / T3.5."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.bridge import protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.bridge.runtime_pool import PoolOperation
from nexo.bridge.service_ports import FileBridgeStatePort
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.context_items import ContextItemStore
from nexo.conversation_bus import (
    INTERCOM_UNTRUSTED_NOTICE,
    MAX_INTERCOM_HOPS,
    MAX_SPAWNED_THREADS_PER_TURN,
    ConversationBusError,
    ConversationIntercomBus,
    IntercomEnvelope,
    ThreadCycleError,
    ThreadHopLimitError,
    ThreadLinkMetadata,
    ThreadNotFoundError,
    ThreadPermissionEscalationError,
    ThreadProjectIsolationError,
    ThreadSpawnLimitError,
    bind_intercom_runtime,
    cap_child_permission,
    intercom_turn_scope,
)
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.execution_capabilities import capability_scope
from nexo.hooks import HookRegistry
from nexo.inventory import ProjectInventory
from nexo.jobs import AgentJob
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.runtime.storage import JobStore
from nexo.shell_runner import SafeShellRunner
from nexo.tool_registry_views import EXPLORER_ALLOWED_TOOLS, ScopedToolRegistryView
from nexo.tools import AgentToolRegistry
from nexo.workspace_locks import LockAcquireResult, WorkspaceLockManager
from tests.test_builtin_commands import _make_context
from tests.test_context_http import _FakeHandler, _FakeRegistry, _Parsed, dispatch_context_post


def _make_catalog_and_mux(
    tmp_path: Path,
    *,
    parallelism: int = 2,
    project_dirname: str = "proj_a",
    parent_mode: PermissionMode = PermissionMode.ACCEPT_EDITS,
    engine_factory=None,
    model_settings=None,
) -> tuple[Path, Path, ConversationCatalog, BridgeMultiplexer, list[dict]]:
    data_root = tmp_path / "data"
    project_dir = tmp_path / project_dirname
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    store = ConversationScopeStore(data_root)
    catalog = ConversationCatalog(store)
    root_summary = catalog.create(title="Principal", activate=True)
    store.update(
        root_summary.conversation_id,
        lambda sc: sc.open_as_project(project_dir, data_root=data_root).with_permission_mode(
            parent_mode, warning_accepted=(parent_mode is PermissionMode.AUTOMATIC)
        ),
    )

    events: list[dict] = []

    class _DefaultFakeEngine:
        def __init__(self, cid: str) -> None:
            self.conversation_id = cid
            self.conversation_scope = store.load(cid)
            self.conversation_scope_store = store
            ctx = ProjectContextManager(project_dir, ".nexo_data")
            inv = ProjectInventory(project_context=ctx, index_file=ctx.profile.index_file, max_file_chars=2000)
            self.tool_registry = AgentToolRegistry(
                project_context=ctx,
                inventory=inv,
                patcher=RepoPatcher(ctx),
                shell_runner=SafeShellRunner(project_dir, timeout_seconds=10),
                conversation_scope_store=store,
            )
            self.session = SimpleNamespace(
                memory=SimpleNamespace(snapshot=lambda: ([], "")),
                transcript=None,
            )
            self.calls: list[str] = []

        def close(self) -> None:
            pass

        def process(self, user_input: str, **_kwargs) -> str:
            self.calls.append(user_input)
            return f"eco[{self.conversation_id}]: {user_input.splitlines()[0]}"

    mux = BridgeMultiplexer(
        engine_factory or _DefaultFakeEngine,
        events.append,
        initial_conversation_id=root_summary.conversation_id,
        state_port=FileBridgeStatePort(data_root),
        lifecycle=ConversationCatalogLifecycleAdapter(catalog),
        model_settings=model_settings,
        drain_on_close=True,
    )
    mux.pool.set_parallelism(parallelism)
    return data_root, project_dir, catalog, mux, events


# ---------------------------------------------------------------------------
# Pruebas unitarias directas del bus durable (nexo/conversation_bus.py)
# ---------------------------------------------------------------------------


def test_bus_unit_links_cycles_hops_spawns_idempotency_redaction_and_inbox(tmp_path: Path) -> None:
    bus = ConversationIntercomBus(tmp_path / "intercom")
    assert cap_child_permission(PermissionMode.ACCEPT_EDITS) is PermissionMode.ASK
    assert cap_child_permission(PermissionMode.AUTOMATIC, "accept_edits") is PermissionMode.ACCEPT_EDITS
    with pytest.raises(ThreadPermissionEscalationError):
        cap_child_permission(PermissionMode.ASK, "automatic")
    with pytest.raises(ConversationBusError):
        cap_child_permission(PermissionMode.ASK, "modo_inventado")

    with pytest.raises(ThreadCycleError):
        ThreadLinkMetadata(
            thread_id="a", parent_id="a", project_id="p1", permission_mode="ask", created_at="2026-01-01T00:00:00Z"
        )
    with pytest.raises(ThreadProjectIsolationError):
        ThreadLinkMetadata(
            thread_id="b", parent_id="a", project_id="   ", permission_mode="ask", created_at="2026-01-01T00:00:00Z"
        )
    with pytest.raises(ConversationBusError):
        ThreadLinkMetadata(
            thread_id="b",
            parent_id="a",
            project_id="p1",
            permission_mode="ask",
            created_at="2026-01-01T00:00:00Z",
            status="invalid_status",
        )
    with pytest.raises(ConversationBusError):
        IntercomEnvelope(
            message_id="m1",
            correlation_id="c1",
            kind="bad_kind",
            source_thread_id="a",
            target_thread_id="b",
            project_id="p1",
            payload={},
            hop_count=1,
            call_chain=("a",),
            created_at="2026-01-01T00:00:00Z",
        )
    with pytest.raises(ThreadHopLimitError):
        IntercomEnvelope(
            message_id="m1",
            correlation_id="c1",
            kind="handoff",
            source_thread_id="a",
            target_thread_id="b",
            project_id="p1",
            payload={},
            hop_count=MAX_INTERCOM_HOPS + 1,
            call_chain=("a",),
            created_at="2026-01-01T00:00:00Z",
        )

    # Tope de 6 spawns en un mismo turno; el 7mo falla cerrado sin escribir.
    for idx in range(MAX_SPAWNED_THREADS_PER_TURN):
        link = bus.register_link(
            "root",
            f"child-{idx}",
            project_id="proj-1",
            parent_permission_mode=PermissionMode.ACCEPT_EDITS,
            title=f"Hilo {idx} ghp_1234567890abcdef1234567890abcdef1234",
            turn_id="turn-99",
        )
        assert link.permission_mode == "ask"
        assert "ghp_" not in link.title

    assert len(bus.list_links(parent_id="root", project_id="proj-1")) == MAX_SPAWNED_THREADS_PER_TURN
    with pytest.raises(ThreadSpawnLimitError):
        bus.register_link(
            "root",
            "child-7",
            project_id="proj-1",
            parent_permission_mode=PermissionMode.ACCEPT_EDITS,
            turn_id="turn-99",
        )

    # Ciclo jerarquico: un ancestro no puede quedar debajo de su descendiente.
    with pytest.raises(ThreadCycleError):
        bus.register_link(
            "child-0",
            "root",
            project_id="proj-1",
            parent_permission_mode=PermissionMode.ASK,
        )

    # Configurar link sin amplificar permisos.
    updated = bus.configure_link(
        "child-0",
        status="paused",
        permission_mode="accept_edits",
        parent_permission_mode=PermissionMode.ACCEPT_EDITS,
    )
    assert updated.status == "paused" and updated.permission_mode == "accept_edits"
    with pytest.raises(ThreadPermissionEscalationError):
        bus.configure_link("child-0", permission_mode="automatic", parent_permission_mode=PermissionMode.ACCEPT_EDITS)
    with pytest.raises(ThreadNotFoundError):
        bus.configure_link("no-existe", status="paused", parent_permission_mode=PermissionMode.ASK)

    # Handoff redactado con cabecera D7 + idempotencia + mark_processed + persistencia JSONL bajo concurrencia.
    secret = "sk-proj-secret1234567890abcdef"
    env1, created1 = bus.send_message(
        source_thread_id="root",
        target_thread_id="child-0",
        kind="handoff",
        objective=f"Analiza {secret}",
        data="Linea con token=supersecret123",
        source_title="Padre\nSecret",
        files_of_interest=("app.py", "sk-proj-secret1234567890abcdef.py"),
        source_project_id="proj-1",
        target_project_id="proj-1",
        source_permission_mode=PermissionMode.ACCEPT_EDITS,
        target_permission_mode=PermissionMode.ASK,
        idempotency_key="idem-1",
    )
    assert created1 is True
    assert "[Encargo desde hilo Padre Secret (root)]" in env1.payload["rendered_message"]
    assert INTERCOM_UNTRUSTED_NOTICE in env1.payload["rendered_message"]
    assert secret not in json.dumps(env1.to_dict())
    assert "supersecret123" not in json.dumps(env1.to_dict())

    env_dup, created_dup = bus.send_message(
        source_thread_id="root",
        target_thread_id="child-0",
        kind="handoff",
        objective="Analiza otra cosa",
        source_project_id="proj-1",
        target_project_id="proj-1",
        idempotency_key="idem-1",
    )
    assert created_dup is False and env_dup.message_id == env1.message_id

    # Aislamiento de proyecto y ciclo/saltos.
    with pytest.raises(ThreadProjectIsolationError):
        bus.send_message(
            source_thread_id="root",
            target_thread_id="child-0",
            source_project_id="proj-1",
            target_project_id="proj-2",
        )
    with pytest.raises(ThreadCycleError):
        bus.send_message(
            source_thread_id="child-0",
            target_thread_id="root",
            source_project_id="proj-1",
            target_project_id="proj-1",
            call_chain=("root", "child-0"),
            hop_count=1,
        )
    with pytest.raises(ThreadHopLimitError):
        bus.send_message(
            source_thread_id="child-0",
            target_thread_id="child-1",
            source_project_id="proj-1",
            target_project_id="proj-1",
            hop_count=MAX_INTERCOM_HOPS,
        )
    with pytest.raises(ThreadPermissionEscalationError):
        bus.send_message(
            source_thread_id="child-1",
            target_thread_id="child-0",
            source_project_id="proj-1",
            target_project_id="proj-1",
            source_permission_mode=PermissionMode.ASK,
            target_permission_mode=PermissionMode.AUTOMATIC,
        )

    # Lectura con mark_delivered y cierre idempotente con mark_processed.
    unread = bus.read_inbox("child-0", mark_delivered=True)
    assert len(unread) == 1 and unread[0].delivered is True
    assert bus.mark_processed("child-0", env1.message_id) is True
    assert bus.mark_processed("child-0", env1.message_id) is False
    assert bus.read_inbox("child-0") == ()
    assert len(bus.read_inbox("child-0", include_processed=True)) == 1

    # Concurrencia de escrituras JSONL sin corrupcion.
    bus.configure_link("child-0", status="closed", parent_permission_mode=PermissionMode.ACCEPT_EDITS)
    with pytest.raises(ConversationBusError):
        bus.send_message(
            source_thread_id="root",
            target_thread_id="child-0",
            source_project_id="proj-1",
            target_project_id="proj-1",
        )

    def _concurrent_send(idx: int) -> None:
        bus.send_message(
            source_thread_id="root",
            target_thread_id="child-1",
            objective=f"concurrent-{idx}",
            source_project_id="proj-1",
            target_project_id="proj-1",
            idempotency_key=f"conc-{idx}",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_concurrent_send, range(12)))
    assert len(bus.read_inbox("child-1", limit=50)) == 12


# ---------------------------------------------------------------------------
# Escenarios T3.5 integrados sobre BridgeMultiplexer y ConversationRuntimePool
# ---------------------------------------------------------------------------


def test_p8_escenario1_spawn_handoff_reply_preserva_foco_y_c3_d7(tmp_path: Path) -> None:
    _data_root, _proj, catalog, mux, events = _make_catalog_and_mux(tmp_path)
    root_id = mux.active_conversation_id
    secret = "sk-proj-abc1234567890xyz999"
    try:
        child_payload, link = mux.spawn_background_conversation(root_id, title="Auditor", turn_id="t1")
        child_id = link.thread_id
        assert mux.active_conversation_id == root_id
        assert link.permission_mode == "ask"
        assert catalog.get(child_id).permission_mode is PermissionMode.ASK

        result = mux.dispatch_intercom_turn(
            root_id,
            child_id,
            objective=f"Revisa app.py sin revelar {secret}",
            data=f"Token={secret}",
            files_of_interest=("app.py",),
        )
        assert result["status"] == "ok"
        assert mux.active_conversation_id == root_id
        assert secret not in result["reply"]

        parent_inbox = mux.intercom.bus.read_inbox(root_id, include_processed=True)
        assert len(parent_inbox) == 1
        assert parent_inbox[0].kind == "reply"
        assert "[Encargo desde hilo " in parent_inbox[0].payload["header"]
        assert INTERCOM_UNTRUSTED_NOTICE in parent_inbox[0].payload["untrusted_notice"]
        assert any(ev.get("type") == "conversation.created" or ev.get("change") == "created" for ev in events)
    finally:
        mux.close()


def test_intercom_model_settings_persist_before_turn_and_do_not_change_parent(tmp_path: Path) -> None:
    parent_model = "ollama:parent"
    child_model = "ollama:child"
    cloud_model = "anthropic:cloud"
    observed = []

    def sync_engine(engine, scope) -> None:
        observed.append((scope.conversation_id, scope.model_target_id, scope.reasoning_effort.value))

    model_settings = SimpleNamespace(
        list_models=lambda _scope: (
            {"target_id": parent_model, "scope": "local", "ready": True},
            {"target_id": child_model, "scope": "local", "ready": True},
            {"target_id": cloud_model, "scope": "cloud", "ready": True},
        ),
        sync_engine=sync_engine,
    )
    _data_root, _proj, catalog, mux, events = _make_catalog_and_mux(tmp_path, model_settings=model_settings)
    root_id = mux.active_conversation_id
    catalog.scope_store.update(
        root_id,
        lambda scope: scope.with_model_target(parent_model).with_reasoning_effort("low").with_network_access("docs"),
    )
    try:
        payload, link = mux.spawn_background_conversation(
            root_id, title="Verificador", model_target_id=child_model, reasoning_effort="high"
        )
        child_id = link.thread_id
        assert payload["model_target_id"] == child_model
        assert payload["reasoning_effort"] == "high"
        assert catalog.scope_store.load(child_id).network_access == "docs"
        mux.dispatch_intercom_turn(root_id, child_id, objective="Lee app.py")
        assert (child_id, child_model, "high") in observed

        result = mux.intercom.configure_from_binding(root_id, thread_id=child_id, reasoning_effort="xhigh")
        assert result["reasoning_effort"] == "xhigh"
        assert any(event["type"] == "conversation.scope" and event["conversation_id"] == child_id for event in events)
        assert catalog.scope_store.load(root_id).reasoning_effort.value == "low"
        assert mux.active_conversation_id == root_id

        payload, _link = mux.spawn_background_conversation(root_id, model_target_id="ollama:missing")
        assert payload["model_target_id"] == parent_model
        assert payload["model_fallback_reason"] == "requested_model_unavailable"
        before = catalog.list()
        with pytest.raises(ConversationBusError, match="requiere autorizacion"):
            mux.spawn_background_conversation(root_id, model_target_id=cloud_model)
        assert catalog.list() == before
    finally:
        mux.close()


def test_background_handoff_waits_in_inbox_then_retires_once_with_honest_status(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    dispatched = []

    class Engine:
        def __init__(self, conversation_id: str) -> None:
            self.conversation_id = conversation_id
            self.session = SimpleNamespace(memory=SimpleNamespace(snapshot=lambda: ([], "")), transcript=None)
            self.last_task_state = None

        def process(self, text: str, **kwargs) -> str:
            if text == "ocupa el hijo":
                started.set()
                assert release.wait(8)
                return "libre"
            dispatched.append((text, kwargs.get("mission_mode")))
            self.last_task_state = SimpleNamespace(status="blocked")
            return "No puedo realizar el encargo."

        def close(self) -> None:
            pass

    _root, _proj, _catalog, mux, _events = _make_catalog_and_mux(tmp_path, parallelism=1, engine_factory=Engine)
    parent = mux.active_conversation_id
    _payload, child = mux.spawn_background_conversation(parent, title="Revisor")
    try:
        mux.handle({"type": "chat", "id": "hold", "conversation_id": child.thread_id, "text": "ocupa el hijo"})
        assert started.wait(8)
        send = mux.intercom.binding_for(parent).send_fn
        assert send is not None
        kwargs = {
            "target_thread_id": child.thread_id,
            "objective": "Lee app.py",
            "wait": False,
            "idempotency_key": "once",
        }
        result = send(**kwargs)
        assert result["status"] == "delivered_to_inbox"
        assert not dispatched
        assert send(**kwargs)["deduplicated"] is True
        release.set()
        deadline = time.monotonic() + 8
        while not (parent_inbox := mux.intercom.bus.read_inbox(parent)):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert len(dispatched) == 1
        assert parent_inbox[0].kind == "error"
        assert parent_inbox[0].reply_to_id == result["message_id"]
        assert not mux.intercom.bus.read_inbox(child.thread_id)
        assert send(**kwargs)["status"] == "blocked"
        assert mux.active_conversation_id == parent
    finally:
        release.set()
        mux.close()


def test_intercom_handoff_transfers_scoped_redacted_references(tmp_path: Path) -> None:
    _root, project, catalog, mux, _events = _make_catalog_and_mux(tmp_path)
    parent = mux.active_conversation_id
    source = catalog.scope_store.load(parent)
    source_data = catalog.scope_store.conversation_dir(parent) / "runtime"
    context = ProjectContextManager.from_conversation_scope(source, source_data, ".nexo_data")
    fake_token = "ghp_abc123ABC456def789GHI012jkl345MNO6"
    handler = _FakeHandler(_FakeRegistry(context), body={"kind": "text", "text": f"Resumen. token={fake_token}"})
    assert dispatch_context_post(handler, _Parsed("/context/items")) and handler.status == 201
    item_id = handler.payload["id"]
    job = JobStore.for_data_dir(source_data).create(
        AgentJob.create(kind="task", objective="Revisar", input_query="Revisar")
    )
    try:
        _payload, child = mux.spawn_background_conversation(parent, title="Revisor")
        registry = mux._session_for(parent).engine.tool_registry
        with intercom_turn_scope(mux.intercom.binding_for(parent)):
            result = registry.execute(
                "thread_send",
                _source="turn_tool_loop",
                target_conversation_id=child.thread_id,
                message="Revisa el contexto sin editar",
                kind="job_handoff",
                file_refs=["app.py"],
                context_item_ids=[item_id],
                job_id=job.job_id,
                staged_patch={"path": "app.py", "content": f"token={fake_token}"},
                wait=True,
            )
            forbidden = registry.execute(
                "thread_send",
                _source="turn_tool_loop",
                target_conversation_id=child.thread_id,
                message="Lee",
                file_refs=["../private"],
            )
        assert result.status == "ok", result.output
        assert forbidden.blocked_reason == "invalid_intercom_file_ref"
        (envelope,) = mux.intercom.bus.read_inbox(child.thread_id, include_processed=True)
        assert envelope.kind == "job_handoff"
        assert envelope.payload["files_of_interest"] == ["app.py"]
        assert envelope.payload["work_context"]["job_id"] == job.job_id
        assert envelope.payload["work_context"]["context_items"][0]["id"] == item_id
        assert "staged_patch" in envelope.payload["work_context"]
        (received,) = mux._session_for(child.thread_id).engine.calls
        assert INTERCOM_UNTRUSTED_NOTICE in received and fake_token not in received
        assert "Referencias sin autoridad de ejecucion" in received
        clones = ContextItemStore(catalog.scope_store.conversation_dir(child.thread_id) / "runtime").list()
        assert len(clones) == 1 and clones[0].provenance["project_id"] == source.project_id
        assert clones[0].trust_level == "untrusted" and fake_token not in clones[0].sanitized_preview
        assert (project / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    finally:
        mux.close()


def test_intercom_approval_status_is_published_without_the_child_token(tmp_path: Path) -> None:
    token = "confirmar-cambio-en-el-hijo"

    class Engine:
        def __init__(self, conversation_id: str) -> None:
            self.conversation_id = conversation_id
            self.pending_patch = None
            self.session = SimpleNamespace(memory=SimpleNamespace(snapshot=lambda: ([], "")), transcript=None)

        def process(self, text: str, **_kwargs) -> str:
            if text == "/deny":
                self.pending_patch = None
                return "Cambio rechazado"
            self.pending_patch = SimpleNamespace(
                confirmation_policy="confirm_strict", confirmation_token=token, summary="Aplica el cambio en el hijo"
            )
            return f"Aprobacion requerida: {token}"

        def close(self) -> None:
            pass

    _root, _project, _catalog, mux, events = _make_catalog_and_mux(tmp_path, engine_factory=Engine)
    parent = mux.active_conversation_id
    try:
        _payload, child = mux.spawn_background_conversation(parent, title="Revisor")
        result = mux.dispatch_intercom_turn(parent, child.thread_id, objective="Revisa")
        assert result["status"] == "awaiting_approval"
        assert token not in result["reply"]
        (receipt,) = mux.intercom.bus.read_inbox(parent)
        assert receipt.kind == "status" and receipt.payload["result_status"] == "awaiting_approval"
        assert token not in json.dumps(receipt.to_dict())
        assert any(
            event["type"] == protocol.EVT_APPROVAL and event["conversation_id"] == child.thread_id for event in events
        )
        assert mux.active_conversation_id == parent
        session = mux._session_for(child.thread_id)
        session.handle(
            {
                "type": "reject",
                "id": "deny-child",
                "conversation_id": child.thread_id,
                "turn_id": receipt.payload["result_turn_id"],
            }
        )
        session.wait(8)
        updated = mux.intercom.bus.read_inbox(parent)
        assert [item.payload["result_status"] for item in updated] == ["awaiting_approval", "denied"]
        assert updated[-1].reply_to_id == receipt.reply_to_id
    finally:
        mux.close()


def test_read_only_parent_cannot_launch_a_writable_child(tmp_path: Path) -> None:
    _root, _project, catalog, mux, _events = _make_catalog_and_mux(tmp_path)
    parent = mux.active_conversation_id
    registry = mux._session_for(parent).engine.tool_registry
    try:
        before = len(catalog.list())
        with capability_scope("EXPLORE"), intercom_turn_scope(mux.intercom.binding_for(parent)):
            denied = registry.execute(
                "thread_spawn", _source="turn_tool_loop", title="Editor", objective="Edita app.py", mission_mode="build"
            )
            assert denied.blocked_reason == "mission_mode_read_only"
            assert len(catalog.list()) == before
            allowed = registry.execute(
                "thread_spawn", _source="turn_tool_loop", title="Lector", objective="Describe app.py", auto_start=False
            )
            listed = registry.execute("thread_list", _source="turn_tool_loop")
            inbox = registry.execute("thread_read", _source="turn_tool_loop")
        assert allowed.status == "ok", allowed.output
        assert listed.status == inbox.status == "ok"
        (envelope,) = mux.intercom.bus.read_inbox(allowed.artifacts["thread_id"])
        assert envelope.mission_mode == "EXPLORE"
        assert not envelope.trigger_turn
    finally:
        mux.close()


def test_intercom_loan_preserves_write_fences_and_revalidates_parent_reads(tmp_path: Path) -> None:
    _root, _project, _catalog, mux, _events = _make_catalog_and_mux(tmp_path, parallelism=1)
    parent = mux.active_conversation_id
    lock_manager = WorkspaceLockManager(tmp_path / "locks.json")
    job_store = JobStore.for_data_dir(tmp_path / "jobs-owner")
    job = AgentJob.create(kind="task", objective="Revisar", input_query="Revisar")
    reads = lock_manager.acquire(job_id=job.job_id, targets=("read.py",), mode="read")
    writes = lock_manager.acquire(job_id=job.job_id, targets=("write.py",), mode="write")
    owned = LockAcquireResult(acquired=(*reads.acquired, *writes.acquired))
    job_store.create(job.with_runtime_payload(artifacts={"workspace_lock_result": owned.to_dict()}))
    source_engine = mux._session_for(parent).engine
    source_engine.agent_runtime = SimpleNamespace(
        workspace_locks=lock_manager, job_store=job_store, active_job_id=job.job_id
    )
    try:
        _payload, child = mux.spawn_background_conversation(parent, title="Hijo")
        engine = mux._session_for(child.thread_id).engine

        def process(_text: str, **_kwargs) -> str:
            assert not lock_manager.validate_ownership(job.job_id, lock_result=reads)
            assert lock_manager.heartbeat_job(job.job_id, lock_result=owned)
            assert not lock_manager.acquire(job_id="child", targets=("write.py",), mode="write").ok
            grabbed = lock_manager.acquire(job_id="child", targets=("read.py",), mode="write")
            assert grabbed.ok
            assert not lock_manager.restore_read_fences(job.job_id, reads.acquired)
            lock_manager.release_job("child", lock_result=grabbed)
            return "Completado bajo las cercas del hijo"

        engine.process = process
        outcome = mux.dispatch_intercom_turn(parent, child.thread_id, objective="Verifica el archivo")
        assert outcome["status"] == "ok", outcome
        assert lock_manager.validate_ownership(job.job_id, lock_result=owned)
        assert lock_manager.validate_write_access(job.job_id, targets=("write.py",), lock_result=owned)

        suspended = lock_manager.suspend_read_fences(job.job_id, lock_result=owned)
        lock_manager.release_job(job.job_id, lock_result=suspended)
        lock_manager.acquire(job_id=job.job_id, targets=("read.py",), mode="read")
        assert not lock_manager.restore_read_fences(job.job_id, suspended)
    finally:
        mux.close()


def test_p8_escenario2_parallelism_1_slot_loan_no_deadlock_y_anidado_y_cancel(tmp_path: Path) -> None:
    observed_states: list[str] = []
    catalog_ref: list[ConversationCatalog] = []
    mux_ref: list[BridgeMultiplexer] = []
    grandchild_started = threading.Event()
    slow_child_release = threading.Event()

    class _ChainEngine:
        def __init__(self, cid: str) -> None:
            self.cid = cid
            self.conversation_scope = catalog_ref[0].scope_store.load(cid)
            self.conversation_scope_store = catalog_ref[0].scope_store
            self.tool_registry = SimpleNamespace()
            self.session = SimpleNamespace(memory=SimpleNamespace(snapshot=lambda: ([], "")), transcript=None)

        def close(self) -> None:
            pass

        def process(self, user_input: str, **_kwargs) -> str:
            mux = mux_ref[0]
            if user_input == "TRIGGER_NESTED":
                _, child = mux.spawn_background_conversation(self.cid, title="Hijo-B", turn_id="t_root")
                res = mux.dispatch_intercom_turn(
                    self.cid, child.thread_id, objective="STEP_B", hop_count=0, call_chain=()
                )
                return f"ROOT_GOT:{res['reply']}"
            if "Objetivo: STEP_B" in user_input:
                observed_states.append(mux.pool.state_for(mux.active_conversation_id))
                _, grand = mux.spawn_background_conversation(self.cid, title="Nieto-C", turn_id="t_b")
                res = mux.dispatch_intercom_turn(
                    self.cid,
                    grand.thread_id,
                    objective="STEP_C",
                    hop_count=1,
                    call_chain=(mux.active_conversation_id,),
                )
                return f"B_GOT:{res['reply']}"
            if "Objetivo: STEP_C" in user_input:
                grandchild_started.set()
                return "C_DONE"
            if "Objetivo: SLOW" in user_input:
                slow_child_release.wait(2.0)
                return "SLOW_OK"
            return "OK"

    data_root, _proj, catalog, mux, events = _make_catalog_and_mux(tmp_path, parallelism=1, engine_factory=_ChainEngine)
    catalog_ref.append(catalog)
    mux_ref.append(mux)
    root_id = mux.active_conversation_id
    try:
        mux.handle({"type": "chat", "id": "req-nested", "conversation_id": root_id, "text": "TRIGGER_NESTED"})
        assert grandchild_started.wait(10.0)
        deadline = time.monotonic() + 10.0
        while not any(ev.get("type") == protocol.EVT_MESSAGE and ev.get("conversation_id") == root_id for ev in events):
            assert time.monotonic() < deadline, f"Timeout esperando respuesta anidada: {events}"
            time.sleep(0.02)
        root_msgs = [
            ev["text"]
            for ev in events
            if ev.get("type") == protocol.EVT_MESSAGE and ev.get("conversation_id") == root_id
        ]
        assert root_msgs == ["ROOT_GOT:B_GOT:C_DONE"]
        assert "waiting_delegation" in observed_states
        mux.pool.wait_for_idle(5.0)
        assert mux.pool.state_for(root_id) == protocol.RUNTIME_IDLE

        # Sonda de cancelacion en waiting_delegation libera el slot y drena la cola.
        other = catalog.create(title="Otro", activate=False)
        started_other: list[str] = []
        pool = mux.pool
        assert pool.submit(PoolOperation(root_id, "t-cancel-p", lambda: None)).state == protocol.RUNTIME_RUNNING
        done_loan = threading.Event()
        _, slow_link = mux.spawn_background_conversation(root_id, title="Lento", turn_id="t_slow")

        def _bg_loan() -> None:
            mux.dispatch_intercom_turn(root_id, slow_link.thread_id, objective="SLOW")
            done_loan.set()

        t = threading.Thread(target=_bg_loan, daemon=True)
        t.start()
        deadline2 = time.monotonic() + 5.0
        while pool.state_for(root_id) != "waiting_delegation" and time.monotonic() < deadline2:
            time.sleep(0.01)
        assert (
            pool.submit(
                PoolOperation(other.conversation_id, "t-other", lambda: started_other.append(other.conversation_id))
            ).state
            == protocol.RUNTIME_QUEUED
        )
        assert pool.cancel_waiting_delegation(root_id) is True
        slow_child_release.set()
        assert done_loan.wait(5.0)
        assert started_other == [other.conversation_id]
        pool.complete(other.conversation_id, "t-other")
    finally:
        mux.close()


def test_p8_escenarios3_4_5_tools_hooks_permisos_y_comando_thread(tmp_path: Path) -> None:
    data_root, proj, catalog, mux, _events = _make_catalog_and_mux(tmp_path, parent_mode=PermissionMode.ACCEPT_EDITS)
    root_id = mux.active_conversation_id
    other_proj = tmp_path / "proj_b"
    other_proj.mkdir()
    foreign = catalog.create(title="Ajeno", activate=False)
    catalog.scope_store.update(
        foreign.conversation_id,
        lambda sc: sc.open_as_project(other_proj, data_root=data_root),
    )

    try:
        binding = mux.intercom.binding_for(root_id, turn_id="t-tools")
        root_session = mux._session_for(root_id)
        registry: AgentToolRegistry = root_session.engine.tool_registry

        # C1: explorador NUNCA ve tools thread_*
        explorer_view = ScopedToolRegistryView(registry, allowed_tools=EXPLORER_ALLOWED_TOOLS, read_only=True)
        explorer_names = {spec.name for spec in explorer_view.specs}
        assert not any(name.startswith("thread_") for name in explorer_names)

        # C4: hooks PreToolUse/PostToolUse envuelven thread_spawn via execute().
        hook_log = proj / "hook_thread_log.jsonl"
        hook_script = proj / "hooks" / "audit_thread.py"
        hook_script.parent.mkdir(parents=True, exist_ok=True)
        hook_script.write_text(
            "import json, os\n"
            "from pathlib import Path\n"
            "payload = json.loads(Path(os.environ['NEXO_HOOK_PAYLOAD_FILE']).read_text(encoding='utf-8'))\n"
            f"with open({str(hook_log)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps({'ev': os.environ['NEXO_HOOK_EVENT'], 'tool': payload.get('tool_name')}) + '\\n')\n",
            encoding="utf-8",
        )
        hr = HookRegistry(root_session.engine.tool_registry.project_context)
        staged = hr.request_registration("PreToolUse", "hooks/audit_thread.py", hook_id="pre-thr")
        hr.approve_registration("pre-thr", confirmation_token=staged.confirmation_token, origin="human")
        staged2 = hr.request_registration("PostToolUse", "hooks/audit_thread.py", hook_id="post-thr")
        hr.approve_registration("post-thr", confirmation_token=staged2.confirmation_token, origin="human")

        bind_intercom_runtime(registry, binding)
        try:
            with intercom_turn_scope(binding):
                # Amplificacion rechazada.
                esc = registry.execute(
                    "thread_spawn", _source="agent_runtime", title="Elevado", permission_mode="automatic"
                )
                assert esc.status == "blocked" and esc.blocked_reason == "thread_permission_escalation_blocked"

                # Spawn valido en ask + send + list + read + configure + /thread.
                sp = registry.execute("thread_spawn", _source="agent_runtime", title="Secundario")
                assert sp.status == "ok"
                child_id = sp.artifacts["thread_id"]
                assert sp.artifacts["link"]["permission_mode"] == "ask"

                hook_entries = [json.loads(line) for line in hook_log.read_text(encoding="utf-8").splitlines()]
                assert {"ev": "PreToolUse", "tool": "thread_spawn"} in hook_entries
                assert {"ev": "PostToolUse", "tool": "thread_spawn"} in hook_entries

                # Cross-project rechazado via thread_send.
                bad_proj = registry.execute(
                    "thread_send",
                    _source="agent_runtime",
                    target_thread_id=foreign.conversation_id,
                    objective="Lee otro repo",
                )
                assert bad_proj.status == "blocked" and bad_proj.blocked_reason == "thread_project_isolation_violation"

                sent = registry.execute(
                    "thread_send",
                    _source="agent_runtime",
                    target_thread_id=child_id,
                    objective="Resume app.py",
                )
                assert sent.status == "ok" and "[Encargo desde hilo " in sent.output

                listed = registry.execute("thread_list", _source="agent_runtime")
                assert listed.status == "ok" and child_id in listed.output

                inbox = registry.execute("thread_read", _source="agent_runtime")
                assert inbox.status == "ok" and child_id in inbox.output

                cfg_bad = registry.execute(
                    "thread_configure",
                    _source="agent_runtime",
                    thread_id=child_id,
                    permission_mode="automatic",
                )
                assert cfg_bad.status == "blocked" and cfg_bad.blocked_reason == "thread_permission_escalation_blocked"

                cfg_ok = registry.execute(
                    "thread_configure",
                    _source="agent_runtime",
                    thread_id=child_id,
                    permission_mode="ask",
                    status="paused",
                )
                assert cfg_ok.status == "ok" and cfg_ok.artifacts["link"]["status"] == "paused"
                registry.execute("thread_configure", _source="agent_runtime", thread_id=child_id, status="active")

                # Comando /thread completo desde BuiltinCommandPlugin.
                plugin = BuiltinCommandPlugin()
                ctx = _make_context(tool_registry=registry)
                cmd_help = plugin.handle("/thread help", ctx)
                assert cmd_help.handled and "/thread spawn" in (cmd_help.user_message or "")
                cmd_list = plugin.handle("/thread list", ctx)
                assert cmd_list.handled and child_id in (cmd_list.user_message or "")
                cmd_spawn = plugin.handle("/thread spawn HiloSlash", ctx)
                assert cmd_spawn.handled and "Hilo secundario creado:" in (cmd_spawn.user_message or "")
                cmd_send = plugin.handle(f"/thread send {child_id} Resume via slash", ctx)
                assert cmd_send.handled and f"Respuesta de {child_id}:" in (cmd_send.user_message or "")
                cmd_inbox = plugin.handle("/thread inbox", ctx)
                assert cmd_inbox.handled and "Bandeja" in (cmd_inbox.user_message or "")
                cmd_unknown = plugin.handle("/thread unknown_sub", ctx)
                assert cmd_unknown.handled and "Malla entre conversaciones" in (cmd_unknown.user_message or "")
                cmd_bad_quote = plugin.handle('/thread "unclosed', ctx)
                assert cmd_bad_quote.handled and "Argumentos invalidos" in (cmd_bad_quote.user_message or "")
        finally:
            bind_intercom_runtime(registry, None)

        # Sin binding activo, las tools thread_* y /thread responden de forma controlada sin excepcion.
        unbound_tool = registry.execute("thread_spawn", _source="agent_runtime", title="SinBind")
        assert unbound_tool.status == "blocked" and unbound_tool.blocked_reason == "intercom_not_bound"
        unbound_cmd = BuiltinCommandPlugin().handle("/thread list", _make_context(tool_registry=registry))
        assert unbound_cmd.handled and "solo esta disponible" in (unbound_cmd.user_message or "")
    finally:
        mux.close()
