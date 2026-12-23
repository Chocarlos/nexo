from __future__ import annotations

import json
from unittest.mock import MagicMock

from nexo.command_catalog import (
    PUBLIC_COMMAND_CATALOG,
    PublicCommandDescriptor,
    public_command_names,
    render_public_command_help,
    serialize_public_commands,
)
from nexo.commands.builtin import BuiltinCommandPlugin, LocalCommandHandler
from nexo.intent_classifier import PUBLIC_CONTROL_COMMANDS, IntentClassifier, IntentKind

EXPECTED_PUBLIC_COMMANDS = {
    "/status",
    "/model",
    "/cancel",
    "/resume",
    "/approve",
    "/deny",
    "/effort",
    "/permissions",
    "/web",
    "/working-directories",
    "/add-working-directory",
    "/open-as-project",
    "/roots",
    "/search-files",
    "/read-file",
    "/cancel-search",
    "/doctor",
    "/tool",
    "/approve-tool",
    "/deny-tool",
    "/tools",
    "/init",
    "/help",
    "/dream-status",
    "/keys",
    "/license",
    "/plugins",
    "/skill",
    "/skills",
    "/extras",
    "/worktrees",
    "/mission",
    "/mcp",
    "/proc",
    "/compact",
    "/hooks",
    "/thread",
}


def test_catalog_has_typed_complete_unique_public_surface() -> None:
    assert all(isinstance(command, PublicCommandDescriptor) for command in PUBLIC_COMMAND_CATALOG)
    assert public_command_names() == EXPECTED_PUBLIC_COMMANDS
    assert len(PUBLIC_COMMAND_CATALOG) == len(EXPECTED_PUBLIC_COMMANDS)
    assert PUBLIC_CONTROL_COMMANDS == public_command_names()


def test_catalog_excludes_internal_and_legacy_commands() -> None:
    hidden = {
        "/patch",
        "/apply",
        "/jobs",
        "/job",
        "/tick",
        "/inventory",
        "/reset",
        "/show-reasoning",
        "/deny-cloud",
        "/reject",
    }
    assert public_command_names().isdisjoint(hidden)
    handler = LocalCommandHandler()
    assert all(handler._is_hidden_command(name) for name in hidden)


def test_serialization_is_json_ready_stable_and_defensive() -> None:
    first = serialize_public_commands()
    second = serialize_public_commands()

    assert first == second
    assert json.dumps(first, ensure_ascii=False, separators=(",", ":")) == json.dumps(
        second, ensure_ascii=False, separators=(",", ":")
    )
    assert list(first[0]) == ["name", "description", "usage", "arguments", "keywords", "available"]
    assert all(isinstance(item["arguments"], list) for item in first)
    assert all(isinstance(item["keywords"], list) for item in first)
    assert all(isinstance(item["available"], bool) for item in first)

    first[0]["name"] = "/mutado"
    assert serialize_public_commands()[0]["name"] == "/status"


def test_every_catalog_command_is_classified_as_public_control() -> None:
    classifier = IntentClassifier()
    for command in PUBLIC_COMMAND_CATALOG:
        assert classifier.classify(command.usage).kind is IntentKind.CONTROL_REQUEST, command.name


def test_help_is_derived_from_the_complete_catalog() -> None:
    rendered = render_public_command_help()
    builtin_help = BuiltinCommandPlugin._help_text()
    for command in PUBLIC_COMMAND_CATALOG:
        assert command.usage in rendered
        assert command.description in rendered
        assert command.usage in builtin_help


def test_argument_commands_without_arguments_reach_builtin_usage_path() -> None:
    context = MagicMock()
    context.pending_action = None
    context.pending_patch = None
    context.conversation_scope = None
    context.conversation_scope_store = None
    context.tool_registry = None

    commands = (
        "/add-working-directory",
        "/open-as-project",
        "/search-files",
        "/read-file",
        "/cancel-search",
        "/approve-tool",
        "/deny-tool",
    )
    plugin = BuiltinCommandPlugin()
    for command in commands:
        result = plugin.handle(command, context)
        assert result.handled, command
        assert result.user_message, command


def test_tools_alias_name_is_itself_dispatchable() -> None:
    context = MagicMock()
    context.pending_action = None
    context.pending_patch = None
    context.tool_registry = None
    context.tool_evidence_ledger = None

    result = BuiltinCommandPlugin().handle("/tools", context)

    assert result.handled
    assert result.user_message and "Tool status" in result.user_message
