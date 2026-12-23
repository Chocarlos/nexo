from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from nexo.commands.base import CommandContext
from nexo.commands.legacy_redirect import (
    LEGACY_COMMAND_MESSAGES,
    LegacyRedirectPlugin,
    _command_name,
    _normalize,
    legacy_guidance,
)
from nexo.intent_classifier import PUBLIC_CONTROL_COMMANDS


def _minimal_context() -> CommandContext:
    ctx = MagicMock(spec=CommandContext)
    ctx.pending_action = None
    ctx.pending_patch = None
    ctx.pending_plan = None
    ctx.agent_runtime = None
    return ctx


class TestLegacyRedirectPlugin(unittest.TestCase):
    def setUp(self) -> None:
        self.plugin = LegacyRedirectPlugin()
        self.context = _minimal_context()

    def test_known_legacy_command_returns_handled_true(self) -> None:
        result = self.plugin.handle("/project", self.context)
        self.assertTrue(result.handled)

    def test_known_legacy_command_returns_guidance_message(self) -> None:
        result = self.plugin.handle("/project", self.context)
        self.assertIsNotNone(result.user_message)
        self.assertIn("project", result.user_message.lower())

    def test_ui_command_se_retiro_y_apunta_al_reemplazo(self) -> None:
        # NEXO-7d6 bloque B3: /ui deja el catalogo publico y responde con su reemplazo.
        self.assertNotIn("/ui", PUBLIC_CONTROL_COMMANDS)
        result = self.plugin.handle("/ui logs", self.context)
        self.assertTrue(result.handled)
        self.assertIn("nexo ui", result.user_message)
        self.assertIn("F4", result.user_message)

    def test_public_control_command_returns_not_handled(self) -> None:
        # /status, /approve, etc. must pass through to builtins
        for cmd in PUBLIC_CONTROL_COMMANDS:
            with self.subTest(cmd=cmd):
                result = self.plugin.handle(cmd, self.context)
                self.assertFalse(result.handled, f"{cmd} should not be handled by redirect plugin")

    def test_non_command_input_returns_not_handled(self) -> None:
        result = self.plugin.handle("explica el modulo core", self.context)
        self.assertFalse(result.handled)

    def test_empty_input_returns_not_handled(self) -> None:
        result = self.plugin.handle("", self.context)
        self.assertFalse(result.handled)

    def test_all_legacy_commands_are_handled(self) -> None:
        for cmd in LEGACY_COMMAND_MESSAGES:
            with self.subTest(cmd=cmd):
                result = self.plugin.handle(cmd, self.context)
                self.assertTrue(result.handled, f"{cmd} should be handled by redirect plugin")

    def test_result_has_memory_note(self) -> None:
        result = self.plugin.handle("/jobs", self.context)
        self.assertIsNotNone(result.memory_note)

    def test_case_insensitive_command(self) -> None:
        result = self.plugin.handle("/JOBS", self.context)
        self.assertTrue(result.handled)

    def test_command_with_arguments_still_redirected(self) -> None:
        result = self.plugin.handle("/job abc123", self.context)
        self.assertTrue(result.handled)


class TestLegacyGuidance(unittest.TestCase):
    def test_known_command_returns_specific_message(self) -> None:
        result = legacy_guidance("/project")
        self.assertEqual(result, LEGACY_COMMAND_MESSAGES["/project"])

    def test_unknown_command_returns_generic_message(self) -> None:
        result = legacy_guidance("/something_totally_unknown")
        self.assertIn("lenguaje natural", result.lower())

    def test_empty_input_returns_generic_message(self) -> None:
        result = legacy_guidance("")
        self.assertIn("lenguaje natural", result.lower())

    def test_all_known_commands_return_non_empty_messages(self) -> None:
        for cmd in LEGACY_COMMAND_MESSAGES:
            with self.subTest(cmd=cmd):
                result = legacy_guidance(cmd)
                self.assertTrue(result.strip())


class TestCommandName(unittest.TestCase):
    def test_extracts_command_from_slash_prefix(self) -> None:
        self.assertEqual(_command_name("/project"), "/project")

    def test_extracts_base_command_ignoring_args(self) -> None:
        self.assertEqual(_command_name("/job abc123"), "/job")

    def test_returns_empty_for_non_command(self) -> None:
        self.assertEqual(_command_name("hola"), "")

    def test_returns_empty_for_empty_string(self) -> None:
        self.assertEqual(_command_name(""), "")

    def test_preserves_command_after_normalize(self) -> None:
        normalized = _normalize("  /JOBS  ")
        self.assertEqual(_command_name(normalized), "/jobs")


class TestNormalize(unittest.TestCase):
    def test_lowercases_input(self) -> None:
        self.assertEqual(_normalize("/JOBS"), "/jobs")

    def test_strips_whitespace(self) -> None:
        self.assertEqual(_normalize("  /jobs  "), "/jobs")

    def test_collapses_internal_spaces(self) -> None:
        self.assertEqual(_normalize("/job   abc"), "/job abc")

    def test_strips_mojibake_bom_prefix(self) -> None:
        self.assertEqual(_normalize("ï»¿/TICK"), "/tick")


if __name__ == "__main__":
    unittest.main()
