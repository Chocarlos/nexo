"""Ola D: prefijo estatico (bloque 0), layout `tail` y estabilidad del hash entre turnos."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.core import ChatbotEngine
from nexo.memory import ConversationMemory
from nexo.modes import build_static_system_prompt, build_system_prompt, build_turn_guidance
from nexo.prompt_cache import CONTEXT_MARKER, DYNAMIC_MARKERS, GUIDANCE_MARKER, SUMMARY_MARKER, PromptPrefixTracker
from nexo.prompting import PromptComposer
from nexo.router import RouteDecision


def _composer(root: Path | None = None) -> PromptComposer:
    inventory = MagicMock()
    inventory.snapshot.files = []
    return PromptComposer(
        base_prompt="Eres un asistente tecnico.",
        project_name="Proj",
        project_root=root or Path(tempfile.mkdtemp()),
        inventory=inventory,
    )


def _guidance_args(**overrides):
    args = {
        "user_input": "explica algo",
        "effective_mode": "programacion",
        "route_reason": "consulta_general",
        "learning_context": "",
        "dream_context": "",
        "recent_changes": "",
        "looks_like_error_trace": lambda t: False,
        "looks_like_fix_request": lambda t: False,
        "looks_like_generate_request": lambda t: False,
        "reasoning_effort": ReasoningEffort.MEDIUM,
        "prompt_profile": "standard",
    }
    args.update(overrides)
    return args


class StaticBlockTests(unittest.TestCase):
    def test_static_prompt_is_identical_for_any_turn_input(self) -> None:
        composer = _composer()

        first = composer.build_static_system_prompt()
        composer.build_turn_guidance(**_guidance_args(user_input="arregla este traceback", effective_mode="depuracion"))
        second = composer.build_static_system_prompt()

        self.assertEqual(first, second)

    def test_static_prompt_has_no_per_turn_content(self) -> None:
        static = _composer().build_static_system_prompt()

        self.assertIn("asistente tecnico", static)
        self.assertIn("Proj", static)
        self.assertNotIn("Modo actual", static)
        self.assertNotIn("Ruta de trabajo actual", static)
        self.assertNotIn("Valida internamente", static)

    def test_turn_guidance_carries_mode_route_and_fix_hint(self) -> None:
        guidance = _composer().build_turn_guidance(
            **_guidance_args(
                effective_mode="depuracion",
                route_reason="fix_request",
                looks_like_fix_request=lambda t: True,
            )
        )

        self.assertTrue(guidance.startswith(GUIDANCE_MARKER))
        self.assertIn("Modo actual: depuracion", guidance)
        self.assertIn("Ruta de trabajo actual: fix_request", guidance)
        self.assertIn("SEARCH/REPLACE", guidance)

    def test_turn_guidance_changes_with_mode_and_effort_but_static_does_not(self) -> None:
        composer = _composer()
        a = composer.build_turn_guidance(**_guidance_args(effective_mode="programacion"))
        b = composer.build_turn_guidance(
            **_guidance_args(effective_mode="revision", reasoning_effort=ReasoningEffort.XHIGH)
        )

        self.assertNotEqual(a, b)
        self.assertIn("Protocolo XHIGH", b)

    def test_legacy_monolithic_prompt_still_contains_everything(self) -> None:
        composer = _composer()
        legacy = composer.build_system_prompt(**_guidance_args(effective_mode="depuracion"))

        self.assertIn("Modo actual: depuracion", legacy)
        self.assertIn("asistente tecnico", legacy)
        self.assertIn("Ruta de trabajo actual", legacy)

    def test_tool_definitions_extend_the_static_block(self) -> None:
        composer = _composer()

        with_tools = composer.build_static_system_prompt(tool_definitions="Herramientas: read_file")

        self.assertTrue(with_tools.endswith("Herramientas: read_file"))
        self.assertNotEqual(with_tools, composer.build_static_system_prompt())

    def test_modes_builders_are_pure(self) -> None:
        kwargs = {"base_prompt": "b", "project_name": "p", "project_root": "/r"}
        self.assertEqual(build_static_system_prompt(**kwargs), build_static_system_prompt(**kwargs))
        self.assertEqual(
            build_system_prompt(mode="revision", **kwargs),
            "\n\n".join(
                [
                    "b",
                    build_turn_guidance(mode="revision").split("\n", 1)[1],
                    *build_static_system_prompt(**kwargs).split("\n\n")[1:],
                ]
            ),
        )


class MemoryLayoutTests(unittest.TestCase):
    def _memory(self) -> ConversationMemory:
        memory = ConversationMemory(max_messages=10, summary_max_chars=500)
        memory.add("user", "hola")
        memory.add("assistant", "buenas")
        return memory

    def test_head_layout_is_the_legacy_default(self) -> None:
        memory = self._memory()
        memory.load(
            messages=[{"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}], summary="resumen"
        )

        built = memory.build_messages("sistema", active_context="ctx", turn_guidance=GUIDANCE_MARKER + "\nx")

        self.assertEqual([m["role"] for m in built], ["system", "system", "system", "user", "assistant"])
        self.assertTrue(built[1]["content"].startswith(SUMMARY_MARKER))
        self.assertTrue(built[2]["content"].startswith(CONTEXT_MARKER))

    def test_tail_layout_puts_dynamic_context_after_history(self) -> None:
        memory = self._memory()
        memory.load(
            messages=[{"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}], summary="resumen"
        )

        built = memory.build_messages(
            "estatico",
            active_context="ctx",
            turn_guidance=f"{GUIDANCE_MARKER}\nmodo",
            layout="tail",
        )

        self.assertEqual(
            [m["role"] for m in built],
            ["system", "user", "assistant", "system", "system", "system"],
        )
        self.assertEqual(built[0]["content"], "estatico")
        self.assertTrue(built[3]["content"].startswith(SUMMARY_MARKER))
        self.assertTrue(built[4]["content"].startswith(CONTEXT_MARKER))
        self.assertTrue(built[5]["content"].startswith(GUIDANCE_MARKER))

    def test_tail_prefix_only_grows_between_turns(self) -> None:
        memory = ConversationMemory(max_messages=10, summary_max_chars=500)
        memory.add("user", "uno")
        memory.add("assistant", "respuesta uno")
        turn1 = memory.build_messages(
            "estatico", active_context="ctx A", turn_guidance=f"{GUIDANCE_MARKER}\nA", layout="tail"
        )
        memory.add("user", "dos")
        memory.add("assistant", "respuesta dos")
        turn2 = memory.build_messages(
            "estatico", active_context="ctx B", turn_guidance=f"{GUIDANCE_MARKER}\nB", layout="tail"
        )

        static_and_history = turn1[:3]
        self.assertEqual(turn2[:3], static_and_history)  # [system estatico + historial] es prefijo del turno siguiente

    def test_compact_replaces_summary_and_clears_model_history_without_touching_transcript(self) -> None:
        memory = self._memory()
        cleared: list[bool] = []
        memory.on_clear = lambda: cleared.append(True)

        dropped = memory.compact("RESUMEN NUEVO")

        self.assertEqual(dropped, 2)
        self.assertEqual(memory.snapshot(), ([], "RESUMEN NUEVO"))
        self.assertEqual(cleared, [])  # on_clear (transcript) NO se dispara

    def test_compact_respects_summary_max_chars(self) -> None:
        memory = ConversationMemory(max_messages=4, summary_max_chars=20)

        memory.compact("x" * 100)

        self.assertEqual(len(memory.snapshot()[1]), 20)


class PrefixHashTests(unittest.TestCase):
    def test_dynamic_markers_bound_the_stable_prefix(self) -> None:
        tracker = PromptPrefixTracker()
        base = [{"role": "system", "content": "estatico"}]
        digest, stable = tracker.stable_prefix_hash(base)
        self.assertTrue(stable)
        for marker in DYNAMIC_MARKERS:
            with self.subTest(marker=marker):
                extended = [*base, {"role": "system", "content": f"{marker}\nlo que sea"}]
                self.assertEqual(tracker.stable_prefix_hash(extended)[0], digest)

    def test_first_turn_without_history_has_the_same_hash_as_later_turns(self) -> None:
        tracker = PromptPrefixTracker()
        memory = ConversationMemory(max_messages=10, summary_max_chars=500)
        first = memory.build_messages(
            "estatico", active_context="ctx", turn_guidance=f"{GUIDANCE_MARKER}\nx", layout="tail"
        )
        memory.add("user", "hola")
        memory.add("assistant", "buenas")
        later = memory.build_messages(
            "estatico", active_context="otro", turn_guidance=f"{GUIDANCE_MARKER}\ny", layout="tail"
        )

        self.assertEqual(tracker.stable_prefix_hash(first), tracker.stable_prefix_hash(later))


class EngineTurnPrefixTests(unittest.TestCase):
    """Golden: dos turnos reales de la misma sesion producen el MISMO hash de prefijo."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"layout-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _engine(self, layout: str) -> ChatbotEngine:
        return ChatbotEngine._create_for_project(Settings(workspace_path=self.root, prompt_layout=layout), self.root)

    @staticmethod
    def _route(reason: str) -> RouteDecision:
        return RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason=reason,
        )

    def _prepare(self, engine: ChatbotEngine, user_input: str, reason: str, mode: str) -> list[dict[str, str]]:
        messages, *_ = engine.response_cycle._prepare_messages_for_alias(
            alias="local_fast",
            user_input=user_input,
            agent_query=user_input,
            effective_mode=mode,
            route=self._route(reason),
            context_text="contexto distinto " + user_input,
        )
        return messages

    def test_two_consecutive_turns_share_the_prefix_hash(self) -> None:
        engine = self._engine("tail")
        tracker = PromptPrefixTracker()

        first = self._prepare(engine, "explica el proyecto", "consulta_general", "programacion")
        engine.session.memory.add("user", "explica el proyecto")
        engine.session.memory.add("assistant", "claro, es un runtime")
        second = self._prepare(engine, "arregla este traceback en example.py", "fix_request", "depuracion")

        self.assertEqual(tracker.stable_prefix_hash(first), tracker.stable_prefix_hash(second))
        self.assertTrue(tracker.stable_prefix_hash(second)[1])
        # La guia dinamica sigue llegando (en otra posicion): ultimo system antes del user final.
        self.assertTrue(second[-2]["content"].startswith(GUIDANCE_MARKER))
        self.assertIn("Modo actual: depuracion", second[-2]["content"])
        self.assertEqual(second[-1]["role"], "user")

    def test_head_layout_keeps_the_previous_behavior(self) -> None:
        engine = self._engine("head")

        messages = self._prepare(engine, "explica el proyecto", "consulta_general", "programacion")

        self.assertIn("Modo actual: programacion", messages[0]["content"])
        self.assertFalse(any(m["content"].startswith(GUIDANCE_MARKER) for m in messages))

    def test_invalid_layout_env_falls_back_to_tail(self) -> None:
        self.assertEqual(Settings(workspace_path=self.root, prompt_layout="otra-cosa").prompt_layout, "tail")


if __name__ == "__main__":
    unittest.main()
