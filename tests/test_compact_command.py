"""Ola D: `/compact` (compactacion semantica) de punta a punta."""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.compaction import (
    SECTION_TITLES,
    SUMMARY_HEADER,
    CompactionError,
    anchor_evidence_in_summary,
    build_compaction_messages,
    collect_modified_paths,
    collect_read_paths,
    parse_compaction,
)
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.core import ChatbotEngine
from nexo.prompt_cache import GUIDANCE_MARKER, SUMMARY_MARKER

GOOD_MODEL_OUTPUT = """OBJETIVO ACTIVO:
- Arreglar el timeout del gate en nexo/http_server.py

ARCHIVOS LEIDOS Y MODIFICADOS:
- nexo/http_server.py: leido
- tests/test_http.py: modificado (agrega caso de timeout)

DECISIONES TOMADAS:
- Subir el timeout a 30 s en vez de reintentar

ERRORES PENDIENTES:
- test_gate_11 sigue fallando por red
"""


class CompactionModuleTests(unittest.TestCase):
    def test_prompt_demands_the_four_sections_and_redacts_secrets(self) -> None:
        messages = [
            {"role": "user", "content": "usa la clave sk-abcdefghijklmnopqrstuvwxyz0123 para probar"},
            {"role": "assistant", "content": "listo"},
        ]

        prompt = build_compaction_messages(messages, "resumen previo", summary_max_chars=2500, focus="el gate")

        system, user = prompt[0]["content"], prompt[1]["content"]
        for title in SECTION_TITLES:
            self.assertIn(title, system)
        self.assertIn("2500", system)
        self.assertIn("Prioriza lo relacionado con: el gate", system)
        self.assertIn("Resumen previo de la sesion", user)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz0123", user)

    def test_prompt_keeps_the_most_recent_messages_when_too_long(self) -> None:
        messages = [{"role": "user", "content": f"mensaje-{n} " + "x" * 1500} for n in range(40)]

        user = build_compaction_messages(messages, "", summary_max_chars=2500)[1]["content"]

        self.assertIn("mensajes anteriores omitidos", user)
        self.assertIn("mensaje-39", user)
        self.assertNotIn("mensaje-0 ", user)

    def test_parse_keeps_the_four_sections_and_header(self) -> None:
        summary = parse_compaction(GOOD_MODEL_OUTPUT, max_chars=2500)

        self.assertTrue(summary.startswith(SUMMARY_HEADER))
        for title in SECTION_TITLES:
            self.assertIn(title, summary)
        self.assertIn("nexo/http_server.py: leido", summary)
        self.assertIn("test_gate_11 sigue fallando por red", summary)

    def test_parse_fills_missing_sections_and_tolerates_markdown(self) -> None:
        raw = "```\n## **OBJETIVO ACTIVO:** terminar la ola\n\n### DECISIONES TOMADAS:\n* usar tail\n```"

        summary = parse_compaction(raw, max_chars=2500)

        self.assertIn("- terminar la ola", summary)
        self.assertIn("- usar tail", summary)
        self.assertIn("ARCHIVOS LEIDOS Y MODIFICADOS:\n- (sin datos)", summary)
        self.assertIn("ERRORES PENDIENTES:\n- (sin datos)", summary)

    def test_parse_rejects_output_without_the_expected_format(self) -> None:
        with self.assertRaises(CompactionError):
            parse_compaction("Claro, aqui tienes un resumen en prosa sin secciones.", max_chars=2500)

    def test_parse_respects_the_budget_and_keeps_every_section(self) -> None:
        bulky = "\n".join(f"- archivo_{n}.py: leido y analizado con mucho detalle adicional" for n in range(60))
        raw = "\n".join(f"{title}\n{bulky}" for title in SECTION_TITLES)

        summary = parse_compaction(raw, max_chars=900)

        self.assertLessEqual(len(summary), 900)
        for title in SECTION_TITLES:
            self.assertIn(title, summary)
        self.assertIn("mas)", summary)  # marca de truncado, no silencioso


class CompactCommandEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"compact-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.settings = Settings(workspace_path=self.root)
        self.engine = ChatbotEngine._create_for_project(self.settings, self.root)
        for index in range(3):
            self.engine.session.memory.add("user", f"pregunta {index} sobre example.py")
            self.engine.session.memory.add("assistant", f"respuesta {index}")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _compact(self, text: str = "/compact", *, output: str = GOOD_MODEL_OUTPUT) -> tuple[str, list[dict]]:
        calls: list[dict] = []

        def fake_call_model(messages, alias, **kwargs):
            calls.append({"messages": messages, "alias": alias, **kwargs})
            return SimpleNamespace(response=output)

        with patch.object(self.engine.model_caller, "call_model", side_effect=fake_call_model):
            reply = self.engine.process(text)
        return reply, calls

    def test_compact_replaces_summary_and_keeps_a_live_tail(self) -> None:
        before, _ = self.engine.session.memory.snapshot()
        reply, calls = self._compact()

        self.assertIn("Conversacion compactada", reply)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["alias"], "local_fast")
        self.assertEqual(calls[0]["task_reason"], "compact")
        messages, summary = self.engine.session.memory.snapshot()
        # Los cuatro originales, sin que /compact y su nota desplacen un par.
        self.assertEqual(messages, before[-4:])
        self.assertIn("2 mensaje(s) al resumen", reply)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user", "assistant"])
        rendered = " ".join(str(m.get("content", "")) for m in messages)
        self.assertNotIn("pregunta 0", rendered)
        self.assertTrue(summary.startswith(SUMMARY_HEADER))
        for title in SECTION_TITLES:
            self.assertIn(title, summary)
        self.assertLessEqual(len(summary), self.settings.summary_max_chars)

    def test_transcript_visible_to_the_user_is_preserved(self) -> None:
        before = self.engine.session.transcript.page()["total"]

        self._compact()

        after = self.engine.session.transcript.page()["total"]
        self.assertEqual(after, before + 2)  # comando y nota quedan visibles

    def test_next_turn_sees_the_summary_after_the_static_block(self) -> None:
        self._compact()

        messages, *_ = self.engine.response_cycle._prepare_messages_for_alias(
            alias="local_fast",
            user_input="sigue con el gate",
            agent_query="sigue con el gate",
            effective_mode="programacion",
            route=SimpleNamespace(reason="consulta_general", reasoning_effort=ReasoningEffort.MEDIUM),
            context_text="",
        )

        roles = [m["role"] for m in messages]
        # Estatico, cola viva de 4, resumen, guia, user.
        self.assertEqual(roles, ["system", "user", "assistant", "user", "assistant", "system", "system", "user"])
        self.assertTrue(messages[5]["content"].startswith(SUMMARY_MARKER))
        self.assertIn("http_server.py", messages[5]["content"])
        self.assertTrue(messages[6]["content"].startswith(GUIDANCE_MARKER))

    def test_next_turn_keeps_anchored_paths_in_a_full_size_summary(self) -> None:
        summary = anchor_evidence_in_summary(
            "\n".join(
                f"{title}\n" + "\n".join(f"- dato{i}: " + "x" * 180 for i in range(10)) for title in SECTION_TITLES
            ),
            read_paths=["ruta_critica.py"],
            modified_paths=[],
            max_chars=self.settings.summary_max_chars,
        )
        self.assertGreater(len(summary), 1200)
        self.engine.session.memory.compact(summary, keep_recent=4)
        messages, *_ = self.engine.response_cycle._prepare_messages_for_alias(
            alias="local_fast",
            user_input="sigue",
            agent_query="sigue",
            effective_mode="programacion",
            route=SimpleNamespace(reason="consulta_general", reasoning_effort=ReasoningEffort.MEDIUM),
            context_text="",
        )
        rendered = next(m["content"] for m in messages if m["content"].startswith(SUMMARY_MARKER))
        self.assertIn("ruta_critica.py", rendered)
        for title in SECTION_TITLES:
            self.assertIn(title, rendered)

    def test_summary_survives_a_restart(self) -> None:
        before, _ = self.engine.session.memory.snapshot()
        self._compact()

        reloaded = ChatbotEngine._create_for_project(self.settings, self.root)

        messages, summary = reloaded.session.memory.snapshot()
        self.assertEqual(messages, before[-4:])
        self.assertFalse(any("pregunta 0" in str(m.get("content", "")) for m in messages))  # historial viejo fuera
        self.assertTrue(summary.startswith(SUMMARY_HEADER))
        self.assertIn("OBJETIVO ACTIVO", summary)

    def test_focus_is_forwarded_to_the_compactor(self) -> None:
        _reply, calls = self._compact("/compact enfocate en los tests")

        self.assertIn("enfocate en los tests", calls[0]["messages"][0]["content"])

    def test_invalid_model_output_changes_nothing(self) -> None:
        before = self.engine.session.memory.snapshot()

        reply, _calls = self._compact(output="Aqui va un resumen sin el formato pedido.")

        self.assertIn("No se compacto la conversacion", reply)
        self.assertEqual(self.engine.session.memory.snapshot()[1], before[1])
        self.assertTrue(self.engine.session.memory.snapshot()[0])  # el historial sigue ahi

    def test_model_failure_changes_nothing_and_does_not_leak_secrets(self) -> None:
        before_messages = list(self.engine.session.memory.snapshot()[0])

        with patch.object(
            self.engine.model_caller,
            "call_model",
            side_effect=RuntimeError("fallo con sk-abcdefghijklmnopqrstuvwxyz0123"),
        ):
            reply = self.engine.process("/compact")

        self.assertIn("el modelo local no respondio", reply)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz0123", reply)
        self.assertTrue(self.engine.session.memory.snapshot()[0])
        self.assertGreaterEqual(len(self.engine.session.memory.snapshot()[0]), len(before_messages))

    def test_nothing_to_compact(self) -> None:
        fresh_root = self.root / "vacio"
        fresh_root.mkdir()
        (fresh_root / ".git").mkdir()
        engine = ChatbotEngine._create_for_project(Settings(workspace_path=fresh_root), fresh_root)

        with patch.object(engine.model_caller, "call_model") as call:
            reply = engine.process("/compact")

        self.assertIn("No hay conversacion que compactar", reply)
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class CompactEvidenceAnchorTests(unittest.TestCase):
    """#0229: la seccion ARCHIVOS se ancla con las rutas reales del registro."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"compactev-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("x = 1\n", encoding="utf-8")
        self.settings = Settings(workspace_path=self.root)
        self.engine = ChatbotEngine._create_for_project(self.settings, self.root)
        for index in range(5):
            self.engine.session.memory.add("user", f"pregunta {index} sobre example.py")
            self.engine.session.memory.add("assistant", f"respuesta {index}")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _compact(self) -> str:
        with patch.object(
            self.engine.model_caller,
            "call_model",
            return_value=SimpleNamespace(response=GOOD_MODEL_OUTPUT),
        ):
            return self.engine.process("/compact")

    def test_ledger_y_patcher_anclan_la_seccion_archivos(self) -> None:
        ledger = self.engine.tool_evidence_ledger
        with (
            patch.object(
                ledger,
                "recent",
                return_value=[
                    SimpleNamespace(ok=True, source="turn_tool_loop", affected_path="nexo/validator.py"),
                    SimpleNamespace(ok=False, source="turn_tool_loop", affected_path="nexo/roto.py"),
                    SimpleNamespace(ok=True, source="otro_source", affected_path="nexo/ajeno.py"),
                ],
            ),
            patch.object(
                self.engine.patcher,
                "record_store",
                SimpleNamespace(list_all=lambda: [SimpleNamespace(affected_paths=("app/model.py",))]),
            ),
        ):
            reply = self._compact()

        self.assertIn("Conversacion compactada", reply)
        _, summary = self.engine.session.memory.snapshot()
        files_section = summary.split("ARCHIVOS LEIDOS Y MODIFICADOS:", 1)[1].split("DECISIONES TOMADAS:", 1)[0]
        self.assertIn("[registro determinista] leido: nexo/validator.py", files_section)
        self.assertIn("[registro determinista] modificado: app/model.py", files_section)
        self.assertNotIn("nexo/roto.py", files_section)  # record fallido fuera
        self.assertNotIn("nexo/ajeno.py", files_section)  # source ajeno fuera
        # No duplica lo que el modelo ya listo.
        self.assertEqual(files_section.count("nexo/http_server.py"), 1)


class EvidenceBudgetTests(unittest.TestCase):
    def test_anchors_survive_full_files_section_and_redact(self) -> None:
        raw = GOOD_MODEL_OUTPUT.replace(
            "ARCHIVOS LEIDOS Y MODIFICADOS:", "ARCHIVOS LEIDOS Y MODIFICADOS:\n" + "- dato inventariable\n" * 100
        )
        secret = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
        summary = anchor_evidence_in_summary(
            raw, read_paths=["real/a.py", "real/a.py", secret + ".py"], modified_paths=["real/b.ts"], max_chars=900
        )
        self.assertIn("real/a.py", summary)
        self.assertIn("real/b.ts", summary)
        self.assertEqual(summary.count("real/a.py"), 1)
        self.assertNotIn(secret, summary)
        self.assertLessEqual(len(summary), 900)
        for title in SECTION_TITLES:
            self.assertIn(title, summary)

    def test_missing_section_and_plain_fallback_preserve_context(self) -> None:
        for raw in (
            "Continuar objetivo de pagos\n- Error: pendiente",
            "OBJETIVO ACTIVO:\n- Continuar objetivo de pagos",
        ):
            summary = anchor_evidence_in_summary(raw, read_paths=["a.py"], modified_paths=[], max_chars=900)
            self.assertIn("objetivo de pagos", summary)
            self.assertIn("[registro determinista] leido: a.py", summary)
            for title in SECTION_TITLES:
                self.assertIn(title, summary)

    def test_dedup_uses_whole_path(self) -> None:
        raw = "ARCHIVOS LEIDOS Y MODIFICADOS:\n- src/a.py leido"
        summary = anchor_evidence_in_summary(raw, read_paths=["src/a.py", "a.py"], modified_paths=[], max_chars=2500)
        self.assertEqual(summary.count("src/a.py"), 1)
        self.assertIn("[registro determinista] leido: a.py", summary)

    def test_read_collector_filters_and_keeps_newest_twenty(self) -> None:
        rows = [SimpleNamespace(ok=True, source="turn_tool_loop", affected_path=f"a{i}.py") for i in range(30)]
        rows += [
            SimpleNamespace(ok=False, source="turn_prepass", affected_path="failed.py"),
            SimpleNamespace(ok=True, source="unknown", affected_path="other.py"),
        ]
        ledger = SimpleNamespace(recent=lambda **kwargs: rows)
        paths = collect_read_paths(ledger)
        self.assertEqual(paths, [f"a{i}.py" for i in reversed(range(10, 30))])

    def test_patch_collector_takes_ten_records_not_ten_paths(self) -> None:
        records = [SimpleNamespace(affected_paths=(f"a{i}.py", f"b{i}.py")) for i in range(12)]
        paths = collect_modified_paths(SimpleNamespace(record_store=SimpleNamespace(list_all=lambda: records)))
        self.assertEqual(len(paths), 20)
        self.assertIn("b2.py", paths)
        self.assertNotIn("a1.py", paths)

    def test_collectors_tolerate_absence_and_broken_stores(self) -> None:
        def fail(**kwargs):
            raise OSError("unavailable")

        self.assertEqual(collect_read_paths(None), [])
        self.assertEqual(collect_read_paths(SimpleNamespace(recent=fail)), [])
        self.assertEqual(collect_modified_paths(None), [])
        self.assertEqual(collect_modified_paths(SimpleNamespace(record_store=SimpleNamespace(list_all=fail))), [])
