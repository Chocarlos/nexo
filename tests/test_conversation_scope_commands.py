from __future__ import annotations

import json
import re
from pathlib import Path

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.core import ChatbotEngine


def test_permissions_command_requires_and_persists_automatic_warning(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="permissions-command",
        data_root=data_root,
    )

    warning = engine.process("/permissions automatic")
    assert "ADVERTENCIA" in warning
    assert engine.conversation_scope is not None
    assert engine.conversation_scope.permission_mode is PermissionMode.ASK

    updated = engine.process("/permissions automatic --accept-warning")
    assert "automatic" in updated
    assert engine.conversation_scope.permission_mode is PermissionMode.AUTOMATIC

    restored = ConversationScopeStore(data_root).load("permissions-command")
    assert restored.permission_mode is PermissionMode.AUTOMATIC
    assert restored.automatic_warning_accepted is True


def test_add_working_directory_does_not_open_project(tmp_path: Path) -> None:
    working = tmp_path / "working"
    working.mkdir()
    (working / "visible.txt").write_text("hola", encoding="utf-8")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="add-directory",
        data_root=tmp_path / "data",
    )

    original_project_context = engine.project_context
    original_runtime = engine.agent_runtime
    response = engine.process(f'/add-working-directory "{working}"')

    assert "Carpeta de trabajo anadida" in response
    assert engine.conversation_scope is not None
    assert engine.conversation_scope.primary_working_directory == working.resolve()
    assert engine.conversation_scope.project_id is None
    assert engine.project_context.profile.is_project is False
    assert engine.inventory.snapshot.files == []
    assert engine.project_context is original_project_context
    assert engine.agent_runtime is original_runtime
    assert engine.tool_registry.filesystem_scope_resolver.default_working_directory == working.resolve()


def test_open_as_project_is_explicit_and_enables_inventory(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("print('ok')\n", encoding="utf-8")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="open-project",
        data_root=tmp_path / "data",
    )

    response = engine.process(f'/open-as-project "{project}"')

    assert "Proyecto abierto" in response
    assert engine.conversation_scope is not None
    assert engine.conversation_scope.has_project is True
    assert engine.project_context.profile.is_project is True
    assert "main.py" in {entry.path for entry in engine.inventory.snapshot.files}


def test_cli_tool_ignores_approved_boolean_and_uses_single_use_bound_grant(tmp_path: Path) -> None:
    working = tmp_path / "working"
    working.mkdir()
    target = working / "created.txt"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="cli-tool-approval",
        data_root=tmp_path / "data",
    )
    engine.process(f'/add-working-directory "{working}"')
    payload = json.dumps({"path": str(target), "content": "hola", "approved": True})

    preview = engine.process(f"/tool write_file {payload}")

    assert target.exists() is False
    match = re.search(r"(/approve-tool tool_approval_[^\s]+)", preview)
    assert match is not None
    approval_command = match.group(1)

    applied = engine.process(approval_command)

    assert target.read_text(encoding="utf-8") == "hola"
    assert "creado" in applied.casefold()
    reused = engine.process(approval_command)
    assert "inexistente, expirada" in reused


def test_cli_tool_strict_delete_requires_the_displayed_token(tmp_path: Path) -> None:
    working = tmp_path / "working"
    working.mkdir()
    target = working / "delete-me.txt"
    target.write_text("temporal", encoding="utf-8")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="cli-tool-delete",
        data_root=tmp_path / "data",
    )
    engine.process(f'/add-working-directory "{working}"')
    payload = json.dumps({"path": str(target), "approved": True})

    preview = engine.process(f"/tool delete_path {payload}")

    assert target.exists() is True
    command_line = next(line for line in preview.splitlines() if line.startswith("Requiere aprobacion ligada: "))
    approval_command = command_line.removeprefix("Requiere aprobacion ligada: ")
    approval_id = approval_command.split(maxsplit=2)[1]
    wrong = engine.process(f"/approve-tool {approval_id} token-equivocado")
    assert "token estricto incorrecto" in wrong
    assert target.exists() is True

    deleted = engine.process(approval_command)

    assert target.exists() is False
    assert "eliminada" in deleted.casefold()
