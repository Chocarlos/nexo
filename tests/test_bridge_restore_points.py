import json

from nexo.bridge.restore_points import load_restore_points
from nexo.bridge.session import BridgeSession
from nexo.conversation_scope import ConversationScopeStore
from nexo.patch_snapshot_store import PatchSnapshotStore
from tests.test_bridge_turn_details import Engine, drive


def engine_for(root, store, persistent=True):
    engine = Engine(root)
    engine.conversation_scope_store = store
    if persistent:
        engine.patcher.snapshot_store = PatchSnapshotStore.for_data_dir(engine.project_context.profile.data_dir)
    return engine


def setup(tmp_path, persistent=True):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("value = 1\n", encoding="utf-8")
    store = ConversationScopeStore(tmp_path / "private")
    store.create("a")
    store.create("b")
    engine = engine_for(root, store, persistent)
    emitted = []
    session = BridgeSession(engine, emitted.append, conversation_id="a")
    drive(session, type="chat", text="patch")
    [point] = session.observed_patches()
    return root, store, engine, session, point


def test_persistent_checkpoint_restarts_lists_and_restores_with_fresh_grant(tmp_path):
    root, store, _, first, point = setup(tmp_path)
    patch_id = point[0]
    first.close()
    engine = engine_for(root, store)
    emitted = []
    restarted = BridgeSession(engine, emitted.append, conversation_id="a")
    assert restarted.observed_patches()[0][0] == patch_id
    assert restarted.observed_patches()[0][2]["rollback_available"]
    drive(restarted, type="tool.run", id="prepare", name="restore_patch", args={"patch_id": patch_id})
    gate = [e for e in emitted if e["type"] == "tool.result"][-1]
    assert gate["result"]["requires_approval"]
    assert (root / "app.py").read_text() == "value = 2\n"
    drive(
        restarted,
        type="tool.run",
        id="approve",
        name="restore_patch",
        args={"patch_id": patch_id},
        approval_id=gate["result"]["approval_id"],
        turn_id=gate["turn_id"],
    )
    assert (root / "app.py").read_text() == "value = 1\n"
    restarted.close()
    next_session = BridgeSession(engine_for(root, store), lambda e: None, conversation_id="a")
    assert not next_session.observed_patches()[0][2]["rollback_available"]
    next_session.close()


def test_other_conversation_or_workspace_never_inherits_checkpoint_ownership(tmp_path):
    root, store, engine, first, point = setup(tmp_path)
    assert load_restore_points(engine, "b") == {}
    path = store.conversation_dir("a") / "restore-points.json"
    payload = json.loads(path.read_text())
    payload["root"] = str(tmp_path / "other")
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert load_restore_points(engine, "a") == {}
    path.write_text("{broken", encoding="utf-8")
    assert load_restore_points(engine, "a") == {}
    first.close()


def test_without_persistent_preimages_history_survives_but_cannot_claim_restore(tmp_path):
    root, store, _, first, point = setup(tmp_path, persistent=False)
    first.close()
    next_session = BridgeSession(engine_for(root, store, persistent=False), lambda e: None, conversation_id="a")
    assert next_session.observed_patches()[0][0] == point[0]
    assert not next_session.observed_patches()[0][2]["rollback_available"]
    next_session.close()
