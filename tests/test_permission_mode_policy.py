from __future__ import annotations

from pathlib import Path

import pytest

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.permission_policy import (
    AUTOMATIC_MODE_WARNING,
    PermissionAction,
    PermissionDisposition,
    PermissionModePolicy,
)


@pytest.mark.parametrize("mode", list(PermissionMode))
def test_reads_are_automatic_in_every_mode(mode: PermissionMode) -> None:
    decision = PermissionModePolicy(mode).decide(PermissionAction.read("read_file"))
    assert decision.disposition is PermissionDisposition.ALLOW


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (PermissionMode.ASK, PermissionDisposition.APPROVE),
        (PermissionMode.ACCEPT_EDITS, PermissionDisposition.ALLOW),
        (PermissionMode.AUTOMATIC, PermissionDisposition.ALLOW),
    ],
)
def test_create_or_edit_inside_active_directories(mode: PermissionMode, expected: PermissionDisposition) -> None:
    decision = PermissionModePolicy(mode).decide(PermissionAction.mutate("write_file", external=False))
    assert decision.disposition is expected


@pytest.mark.parametrize("mode", [PermissionMode.ASK, PermissionMode.ACCEPT_EDITS])
def test_external_mutation_is_strict_outside_automatic(mode: PermissionMode) -> None:
    decision = PermissionModePolicy(mode).decide(PermissionAction.mutate("write_file", external=True))
    assert decision.disposition is PermissionDisposition.APPROVE_STRICT


@pytest.mark.parametrize("mode", [PermissionMode.ASK, PermissionMode.ACCEPT_EDITS])
def test_delete_and_overwrite_are_strict_outside_automatic(mode: PermissionMode) -> None:
    policy = PermissionModePolicy(mode)
    assert policy.decide(PermissionAction.delete("delete_path", external=False)).strict
    assert policy.decide(PermissionAction.mutate("write_file", external=False, overwrite=True)).strict


@pytest.mark.parametrize("mode", [PermissionMode.ASK, PermissionMode.ACCEPT_EDITS])
def test_commands_and_cloud_sensitive_egress_require_preview(mode: PermissionMode) -> None:
    policy = PermissionModePolicy(mode)
    command = policy.decide(PermissionAction.execute("run_command"))
    cloud = policy.decide(PermissionAction.cloud_egress("cloud_send", sensitive=True))
    assert command.disposition is PermissionDisposition.APPROVE
    assert command.preview_required is True
    assert cloud.disposition is PermissionDisposition.APPROVE
    assert cloud.preview_required is True


@pytest.mark.parametrize(
    "action",
    [
        PermissionAction.read("read_file"),
        PermissionAction.mutate("write_file", external=True, overwrite=True),
        PermissionAction.delete("delete_path", external=True),
        PermissionAction.execute("run_command"),
        PermissionAction.cloud_egress("cloud_send", sensitive=True),
    ],
)
def test_automatic_bypasses_internal_approvals_and_sandbox(action: PermissionAction) -> None:
    decision = PermissionModePolicy(PermissionMode.AUTOMATIC).decide(action)
    assert decision.disposition is PermissionDisposition.ALLOW
    assert decision.requires_approval is False
    assert decision.bypass_internal_sandbox is True


def test_automatic_warning_is_required_once_per_conversation(tmp_path: Path) -> None:
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("permission-warning")

    pending = PermissionModePolicy.request_mode_change(scope, PermissionMode.AUTOMATIC)
    assert pending.requires_warning_confirmation is True
    assert AUTOMATIC_MODE_WARNING in pending.warning

    accepted = PermissionModePolicy.request_mode_change(
        scope,
        PermissionMode.AUTOMATIC,
        warning_accepted=True,
    )
    assert accepted.requires_warning_confirmation is False
    assert accepted.scope.permission_mode is PermissionMode.AUTOMATIC
    assert accepted.scope.automatic_warning_accepted is True
    store.save(accepted.scope)

    reopened = store.load("permission-warning")
    again = PermissionModePolicy.request_mode_change(reopened, PermissionMode.AUTOMATIC)
    assert again.requires_warning_confirmation is False
