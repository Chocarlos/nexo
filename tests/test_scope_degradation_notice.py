"""NEXO-2a4.35: el degradado a ask por scope.json ausente/ilegible avisa al usuario."""

from __future__ import annotations

from pathlib import Path

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.event_bus import AgentEvent, EventBus
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_context import ProjectContextManager
from nexo.scope_degradation import make_scope_degradation_notifier


def _resolver_with_bus(
    tmp_path: Path, mode: PermissionMode = PermissionMode.AUTOMATIC
) -> tuple[FilesystemScopeResolver, ConversationScopeStore, list[AgentEvent], EventBus]:
    working = tmp_path / "working"
    working.mkdir(exist_ok=True)
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("conv-notice").with_primary_working_directory(working)
    scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
    store.save(scope)
    context = ProjectContextManager.from_conversation_scope(
        scope, store.conversation_dir(scope.conversation_id) / "runtime", ".chatbot_data"
    )
    resolver = FilesystemScopeResolver(context, scope)
    bus = EventBus.for_data_dir(tmp_path / "events-data")
    seen: list[AgentEvent] = []
    bus.subscribe("permission_degraded", seen.append)
    resolver.attach_scope_store(store)
    resolver.attach_degradation_notifier(make_scope_degradation_notifier(bus))
    return resolver, store, seen, bus


def test_missing_scope_json_emits_one_warning_and_degrades_to_ask(tmp_path: Path) -> None:
    resolver, store, seen, _ = _resolver_with_bus(tmp_path)
    assert resolver.conversation_scope.permission_mode is PermissionMode.AUTOMATIC
    assert seen == []

    store.scope_file("conv-notice").unlink()

    for _ in range(5):
        assert resolver.conversation_scope.permission_mode is PermissionMode.ASK

    assert len(seen) == 1
    event = seen[0]
    assert event.severity == "warning"
    assert event.source == "filesystem_scope"
    assert event.payload["conversation_id"] == "conv-notice"
    assert event.payload["cause"] == "missing"
    assert event.payload["previous_mode"] == PermissionMode.AUTOMATIC.value
    reason = str(event.payload["reason"])
    assert reason.startswith("Permiso degradado a ask:")
    assert reason.isascii()


def test_unreadable_scope_json_reports_unreadable_cause(tmp_path: Path) -> None:
    resolver, store, seen, _ = _resolver_with_bus(tmp_path)
    assert resolver.conversation_scope.permission_mode is PermissionMode.AUTOMATIC

    store.scope_file("conv-notice").write_text("{no es json", encoding="utf-8")

    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert [event.payload["cause"] for event in seen] == ["unreadable"]


def test_recovery_then_new_degradation_warns_again(tmp_path: Path) -> None:
    resolver, store, seen, _ = _resolver_with_bus(tmp_path)
    original = resolver.conversation_scope
    scope_file = store.scope_file("conv-notice")

    scope_file.unlink()
    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert len(seen) == 1

    store.save(original)
    assert resolver.conversation_scope.permission_mode is PermissionMode.AUTOMATIC
    assert len(seen) == 1

    scope_file.unlink()
    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert len(seen) == 2


def test_no_warning_when_nothing_was_actually_degraded(tmp_path: Path) -> None:
    resolver, store, seen, _ = _resolver_with_bus(tmp_path, PermissionMode.ASK)
    store.scope_file("conv-notice").unlink()

    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert seen == []


def test_warning_is_persisted_for_surfaces_that_replay_the_event_log(tmp_path: Path) -> None:
    resolver, store, _, bus = _resolver_with_bus(tmp_path)
    assert resolver.conversation_scope is not None
    store.scope_file("conv-notice").unlink()
    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK

    replayed = bus.replay("permission_degraded")
    assert len(replayed) == 1
    assert replayed[0].payload["reason"].startswith("Permiso degradado a ask:")


def test_notifier_failure_never_breaks_the_fail_closed_path(tmp_path: Path) -> None:
    resolver, store, _, _ = _resolver_with_bus(tmp_path)

    def _boom(*_args: object) -> None:
        raise RuntimeError("superficie caida")

    resolver._degraded_notifier = _boom  # noqa: SLF001 - simula un suscriptor roto
    assert resolver.conversation_scope.permission_mode is PermissionMode.AUTOMATIC
    store.scope_file("conv-notice").unlink()

    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
