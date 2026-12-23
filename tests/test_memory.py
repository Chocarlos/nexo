from __future__ import annotations

import unittest

from nexo.memory import ConversationMemory, _deterministic_anchors


class MemoryTests(unittest.TestCase):
    def test_summary_rolls_when_history_exceeds_limit(self) -> None:
        memory = ConversationMemory(max_messages=4, summary_max_chars=500)
        for index in range(6):
            memory.add("user" if index % 2 == 0 else "assistant", f"mensaje {index}")

        messages, summary = memory.snapshot()
        self.assertLessEqual(len(messages), 4)
        self.assertIn("mensaje 0", summary)

    def test_build_messages_includes_active_context(self) -> None:
        memory = ConversationMemory(max_messages=4, summary_max_chars=500)
        memory.add("user", "hola")
        built = memory.build_messages("prompt base", active_context="archivo activo")
        self.assertEqual(built[0]["role"], "system")
        self.assertIn("archivo activo", built[1]["content"])

    def test_build_messages_clips_summary_and_active_context_by_budget(self) -> None:
        memory = ConversationMemory(max_messages=4, summary_max_chars=1200)
        memory.load(messages=[{"role": "user", "content": "hola"}], summary="S" * 900)

        built = memory.build_messages(
            "prompt base",
            active_context="C" * 1200,
            summary_budget_chars=300,
            active_context_budget_chars=400,
        )

        self.assertLessEqual(len(built[1]["content"]), 360)
        self.assertLessEqual(len(built[2]["content"]), 480)
        self.assertIn("...", built[1]["content"])
        self.assertIn("...", built[2]["content"])

    def test_load_filters_roles_and_bounds_persisted_messages(self) -> None:
        memory = ConversationMemory(max_messages=2, summary_max_chars=10)
        memory.load(
            messages=[
                {"role": "system", "content": "drop"},
                {"role": "tool", "content": "drop"},
                {"role": "user", "content": "one"},
                {"role": "assistant", "content": "two"},
                {"role": "user", "content": "three"},
            ],
            summary="S" * 100,
        )

        messages, summary = memory.snapshot()
        self.assertEqual(messages, [{"role": "assistant", "content": "two"}, {"role": "user", "content": "three"}])
        self.assertEqual(summary, "S" * 10)


if __name__ == "__main__":
    unittest.main()


class CompactKeepRecentTests(unittest.TestCase):
    """#0229: cola viva en compact (los ultimos mensajes quedan literales)."""

    def _memory(self, count: int = 6) -> ConversationMemory:
        memory = ConversationMemory(max_messages=20, summary_max_chars=100)
        for index in range(count):
            memory.add("user" if index % 2 == 0 else "assistant", f"m{index}")
        return memory

    def test_keep_recent_conserva_los_ultimos_literalmente(self) -> None:
        memory = self._memory()
        dropped = memory.compact("RESUMEN", keep_recent=4)
        self.assertEqual(dropped, 2)
        messages, summary = memory.snapshot()
        self.assertEqual([m["content"] for m in messages], ["m2", "m3", "m4", "m5"])
        self.assertEqual(summary, "RESUMEN")

    def test_keep_recent_mayor_que_historial_no_falla(self) -> None:
        memory = self._memory(count=3)
        dropped = memory.compact("RESUMEN", keep_recent=10)
        self.assertEqual(dropped, 0)
        messages, _ = memory.snapshot()
        self.assertEqual(len(messages), 3)

    def test_sin_keep_recent_mantiene_la_semantica_actual(self) -> None:
        memory = self._memory()
        dropped = memory.compact("RESUMEN")
        self.assertEqual(dropped, 6)
        messages, _ = memory.snapshot()
        self.assertEqual(messages, [])

    def test_cola_preserva_refs_y_no_dispara_callbacks(self) -> None:
        memory = self._memory()
        memory._messages[-1]["attachment_refs"] = [{"attachment_id": "abc"}]
        tail = memory.snapshot()[0][-4:]
        memory.on_clear = lambda: self.fail("compact no borra el transcript")
        memory.on_add = lambda _: self.fail("compact no duplica el transcript")
        self.assertEqual(memory.compact("resumen", keep_recent=4), 2)
        self.assertEqual(memory.snapshot()[0], tail)


class DeterministicAnchorsTests(unittest.TestCase):
    """#0229: el fallback sin LLM jamas olvida rutas/simbolos/errores."""

    def test_summarize_chunk_extrae_anclas_y_redacta(self) -> None:
        memory = ConversationMemory(max_messages=20, summary_max_chars=800)
        content = (
            "Revisa nexo/tools.py y scripts/run.py por favor; la funcion `execute` falla con "
            "ValueError: invalid args ghp_0123456789abcdefghij y luego IndexError: list index "
            "out of range en app/modulo.tsx de la configuracion"
        )
        summary = memory._summarize_chunk([{"role": "user", "content": content}])
        self.assertIn("[Rutas/simbolos:", summary)
        for anchor in ("nexo/tools.py", "scripts/run.py", "app/modulo.tsx", "execute", "ValueError: invalid args"):
            self.assertIn(anchor, summary)
        # Las ANCLAS viajan redactadas (el backtick podria envolver un secreto).
        anchors = summary.split("[Rutas/simbolos: ", 1)[1].split("] ", 1)[0]
        self.assertNotIn("ghp_0123456789", anchors)

    def test_sin_anclas_el_bullet_es_el_de_siempre(self) -> None:
        memory = ConversationMemory(max_messages=20, summary_max_chars=800)
        summary = memory._summarize_chunk([{"role": "assistant", "content": "palabra " * 60}])
        self.assertNotIn("[Rutas/simbolos:", summary)
        self.assertIn("- Asistente: palabra palabra", summary)
        self.assertTrue(summary.rstrip().endswith("..."))

    def test_anclas_con_tope(self) -> None:
        memory = ConversationMemory(max_messages=20, summary_max_chars=800)
        content = " ".join(f"archivo{index}.py" for index in range(30))
        summary = memory._summarize_chunk([{"role": "user", "content": content}])
        anchors = summary.split("[Rutas/simbolos: ", 1)[1].split("]", 1)[0]
        self.assertLessEqual(len(anchors.split(" ; ")), 12)

    def test_anclas_fuera_del_extracto_orden_limites_y_redaccion(self) -> None:
        secret = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
        content = "x " * 200 + f"`primero` C:\\repo\\a.py\nValueError: fallo con {secret}\napp/b.tsx"
        anchors = _deterministic_anchors(content)
        self.assertLess(anchors.index("`primero`"), anchors.index("C:\\repo\\a.py"))
        self.assertIn("ValueError:", anchors)
        self.assertNotIn(secret, anchors)
        summary = ConversationMemory(20, 2500)._summarize_chunk([{"role": "user", "content": content}])
        self.assertIn("app/b.tsx", summary)
        self.assertNotIn(secret, summary)
        self.assertLessEqual(len(_deterministic_anchors(" ".join(f"{i}_" + "x" * 90 + ".py" for i in range(20)))), 300)
        self.assertEqual(_deterministic_anchors("a.py a.py a.pyc"), "a.py")
