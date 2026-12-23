from __future__ import annotations

import unittest

from nexo.modes import (
    DEFAULT_MODE,
    MODE_PROMPTS,
    available_modes,
    build_system_prompt,
    is_valid_mode,
)


class TestModeConstants(unittest.TestCase):
    def test_default_mode_is_programacion(self) -> None:
        self.assertEqual(DEFAULT_MODE, "programacion")

    def test_mode_prompts_contains_all_expected_modes(self) -> None:
        for mode in ("programacion", "depuracion", "explicacion", "revision"):
            with self.subTest(mode=mode):
                self.assertIn(mode, MODE_PROMPTS)

    def test_each_mode_prompt_mentions_mode(self) -> None:
        for mode, prompt in MODE_PROMPTS.items():
            with self.subTest(mode=mode):
                self.assertIn(mode, prompt)


class TestIsValidMode(unittest.TestCase):
    def test_programacion_is_valid(self) -> None:
        self.assertTrue(is_valid_mode("programacion"))

    def test_depuracion_is_valid(self) -> None:
        self.assertTrue(is_valid_mode("depuracion"))

    def test_explicacion_is_valid(self) -> None:
        self.assertTrue(is_valid_mode("explicacion"))

    def test_revision_is_valid(self) -> None:
        self.assertTrue(is_valid_mode("revision"))

    def test_unknown_mode_is_invalid(self) -> None:
        self.assertFalse(is_valid_mode("hacking"))

    def test_empty_string_is_invalid(self) -> None:
        self.assertFalse(is_valid_mode(""))

    def test_uppercase_is_invalid(self) -> None:
        self.assertFalse(is_valid_mode("Programacion"))


class TestAvailableModes(unittest.TestCase):
    def test_returns_list(self) -> None:
        modes = available_modes()
        self.assertIsInstance(modes, list)

    def test_contains_all_four_modes(self) -> None:
        modes = available_modes()
        for expected in ("programacion", "depuracion", "explicacion", "revision"):
            self.assertIn(expected, modes)

    def test_length_matches_mode_prompts(self) -> None:
        self.assertEqual(len(available_modes()), len(MODE_PROMPTS))


class TestBuildSystemPrompt(unittest.TestCase):
    BASE = "Eres un asistente tecnico."

    def _build(self, mode: str = "programacion", extra_guidance: str | None = None) -> str:
        return build_system_prompt(
            base_prompt=self.BASE,
            mode=mode,
            project_name="MiProyecto",
            project_root="/workspace",
            extra_guidance=extra_guidance,
        )

    def test_includes_base_prompt(self) -> None:
        result = self._build()
        self.assertIn(self.BASE, result)

    def test_includes_mode_prompt(self) -> None:
        result = self._build("programacion")
        self.assertIn("programacion", result)

    def test_includes_project_name(self) -> None:
        result = self._build()
        self.assertIn("MiProyecto", result)

    def test_includes_project_root(self) -> None:
        result = self._build()
        self.assertIn("/workspace", result)

    def test_includes_specialization_line(self) -> None:
        result = self._build()
        self.assertIn("pruebas", result)

    def test_includes_security_constraint(self) -> None:
        result = self._build()
        self.assertIn("peligrosas", result)

    def test_includes_extra_guidance_when_provided(self) -> None:
        result = self._build(extra_guidance="Nota especial de contexto.")
        self.assertIn("Nota especial de contexto.", result)

    def test_no_extra_guidance_section_when_none(self) -> None:
        with_guidance = self._build(extra_guidance="X")
        without_guidance = self._build(extra_guidance=None)
        self.assertGreater(len(with_guidance), len(without_guidance))

    def test_invalid_mode_falls_back_to_default(self) -> None:
        result = self._build("modo_inexistente")
        self.assertIn(MODE_PROMPTS[DEFAULT_MODE], result)

    def test_sections_joined_with_double_newline(self) -> None:
        result = self._build()
        self.assertIn("\n\n", result)

    def test_depuracion_mode_includes_depuracion_guidance(self) -> None:
        result = self._build("depuracion")
        self.assertIn("depuracion", result.lower())

    def test_revision_mode_includes_revision_guidance(self) -> None:
        result = self._build("revision")
        self.assertIn("revision", result.lower())


if __name__ == "__main__":
    unittest.main()
