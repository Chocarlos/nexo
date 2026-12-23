"""Regresiones del lazo cerrado Auto-Dream (P0-B).

Antes de esta correccion el ciclo de sueno persistia ``MetaReflection`` con las
claves ``module_risk_adjustments`` / ``pattern_lines`` / ``intent_weight_overrides``
(como dicts), mientras que ``LearningEngine.build_profile`` leia ``module_risk_scores``
/ ``summary_lines`` / pares anidados. El resultado era un *falso verde*: la prueba
``test_refresh_updates_built_graph_node_risk`` validaba el merge con un esquema
fabricado a mano que el serializador real nunca producia, de modo que en produccion
las senales estructuradas del ciclo de sueno NO llegaban al ``LearningProfile``.

Estas pruebas ejercen la ruta de serializacion REAL (``analyze_traces -> to_dict ->
build_profile``), que es exactamente la que usa ``LearningRuntime.refresh``.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.meta_reflector import MetaReflection, MetaReflector
from nexo.project_context import ProjectContextManager


class NormalizeMetaReflectionTests(unittest.TestCase):
    """``_normalize_meta_reflection`` reconcilia el esquema real y el legacy."""

    def test_none_input_returns_none(self) -> None:
        self.assertIsNone(LearningEngine._normalize_meta_reflection(None))
        self.assertIsNone(LearningEngine._normalize_meta_reflection({}))

    def test_accepts_real_serialized_shape(self) -> None:
        # Forma EXACTA que produce MetaReflection.to_dict() en produccion.
        real = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            pattern_lines=("Meta-reflexion: patron observado",),
            module_risk_adjustments=(("chatbot/router.py", 0.8),),
            intent_weight_overrides=(("debug", (("core", 0.15),)),),
            recommended_actions=("priorizar verificacion en chatbot/router.py",),
        ).to_dict()

        normalized = LearningEngine._normalize_meta_reflection(real)
        assert normalized is not None

        self.assertEqual(normalized["module_risk_scores"], {"chatbot/router.py": 0.8})
        self.assertEqual(normalized["intent_weight_overrides"], [("debug", (("core", 0.15),))])
        self.assertIn("Meta-reflexion: patron observado", normalized["summary_lines"])
        self.assertIn("priorizar verificacion en chatbot/router.py", normalized["recommended_actions"])

    def test_accepts_legacy_direct_shape(self) -> None:
        # Esquema legacy/directo (el que usaban las pruebas previas).
        legacy = {
            "module_risk_scores": {"pkg/a.py": 0.9},
            "summary_lines": ["linea meta"],
            "intent_weight_overrides": [("debug", (("core", 0.2),))],
            "recommended_actions": ["accion sugerida"],
        }

        normalized = LearningEngine._normalize_meta_reflection(legacy)
        assert normalized is not None

        self.assertEqual(normalized["module_risk_scores"], {"pkg/a.py": 0.9})
        self.assertEqual(normalized["intent_weight_overrides"], [("debug", (("core", 0.2),))])
        self.assertEqual(normalized["summary_lines"], ["linea meta"])
        self.assertEqual(normalized["recommended_actions"], ["accion sugerida"])

    def test_ignores_malformed_entries_without_crashing(self) -> None:
        payload = {
            "module_risk_adjustments": [
                {"path": "ok.py", "score": 0.5},
                {"score": 0.9},  # sin path
                "no_es_dict",
                None,
                ("tupla", "no_float"),
            ],
            "intent_weight_overrides": [
                {"intent": "debug", "weights": [{"category": "core", "weight": "x"}]},
                "no_es_dict",
            ],
            "recommended_actions": ["  ", "valida"],
        }

        normalized = LearningEngine._normalize_meta_reflection(payload)
        assert normalized is not None

        self.assertEqual(normalized["module_risk_scores"], {"ok.py": 0.5})
        # La unica recomendacion no vacia sobrevive.
        self.assertEqual(normalized["recommended_actions"], ["valida"])


class BuildProfileFromRealMetaTests(unittest.TestCase):
    """El esquema serializado real ahora alcanza el LearningProfile (cierre del lazo)."""

    def setUp(self) -> None:
        self.tmp = Path(__file__).resolve().parents[1] / ".test_tmp" / f"dream-loop-{uuid4().hex}"
        self.tmp.mkdir(parents=True, exist_ok=True)
        ctx = ProjectContextManager(self.tmp, ".chatbot_data")
        inventory = MagicMock(spec=ProjectInventory)
        inventory.snapshot.files = []
        inventory.snapshot.by_path.return_value = {}
        self.engine = LearningEngine(project_context=ctx, inventory=inventory)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_serializer_contract_uses_adjustments_key(self) -> None:
        # Guarda el contrato del serializador: si alguien renombra esta clave, el
        # normalizador debe seguir reconciliando (este test + el de arriba lo cubren).
        serialized = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            module_risk_adjustments=(("chatbot/x.py", 0.6),),
        ).to_dict()
        self.assertIn("module_risk_adjustments", serialized)
        self.assertNotIn("module_risk_scores", serialized)

    def test_real_meta_raises_module_risk_score_in_profile(self) -> None:
        meta = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            pattern_lines=("Meta-reflexion: bloqueo recurrente",),
            module_risk_adjustments=(("chatbot/router.py", 0.8),),
            recommended_actions=("priorizar verificacion en chatbot/router.py",),
        ).to_dict()

        # Sin meta el modulo no tiene riesgo; con meta (esquema real) el riesgo sube.
        baseline = self.engine.build_profile([], [], [], None)
        self.assertEqual(baseline.module_risk_scores.get("chatbot/router.py", 0.0), 0.0)

        profile = self.engine.build_profile([], [], [], meta)
        self.assertGreaterEqual(profile.module_risk_scores.get("chatbot/router.py", 0.0), 0.8)

    def test_recommended_actions_reach_profile_and_context(self) -> None:
        meta = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            module_risk_adjustments=(("chatbot/router.py", 0.8),),
            recommended_actions=("priorizar verificacion en chatbot/router.py",),
        ).to_dict()

        profile = self.engine.build_profile([], [], [], meta)
        self.assertIn("priorizar verificacion en chatbot/router.py", profile.operational_recommendations)

        # El siguiente turno ve la recomendacion en el contexto del system prompt.
        context = self.engine.render_learning_context(profile)
        self.assertIn("Auto-Dream", context)
        self.assertIn("priorizar verificacion en chatbot/router.py", context)

    def test_empty_meta_leaves_profile_without_recommendations(self) -> None:
        profile = self.engine.build_profile([], [], [], None)
        self.assertEqual(profile.operational_recommendations, ())
        self.assertEqual(self.engine.render_learning_context(profile), "")


class FullDreamCycleSerializationTests(unittest.TestCase):
    """De extremo a extremo con MetaReflector real: analyze -> persist/to_dict -> profile."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"dream-full-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "chatbot" / "storage.py").write_text("def load(): return {}\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.reflector = MetaReflector(
            inventory=self.inventory,
            target_file=self.context.profile.meta_reflection_file,
        )
        self.engine = LearningEngine(project_context=self.context, inventory=self.inventory)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_concentrated_failures_close_the_loop(self) -> None:
        # Fallos concentrados en chatbot/storage.py en varios traces.
        rows = [
            {"blocked_reason": "", "validation_issues": ["error en chatbot/storage.py"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["fallo en chatbot/storage.py"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["chatbot/storage.py sintaxis"], "workflow_nodes": []},
        ]

        reflection = self.reflector.analyze_traces(workflow_rows=rows, reflection_rows=[], memory_rows=[])
        # Provenance poblada de forma determinista.
        self.assertEqual(reflection.analyzed_workflows, 3)
        self.assertGreater(reflection.confidence, 0.0)

        # La ruta REAL: persistir y recargar como hace LearningRuntime.refresh.
        self.reflector.persist(reflection)
        loaded = self.reflector.load()
        assert loaded is not None
        self.assertEqual(loaded.analyzed_workflows, 3)

        profile = self.engine.build_profile([], [], rows, loaded.to_dict())
        # El hotspot detectado eleva el riesgo del modulo en el profile.
        self.assertGreater(profile.module_risk_scores.get("chatbot/storage.py", 0.0), 0.0)
        # Y produce una recomendacion accionable observable en el siguiente turno.
        self.assertTrue(any("storage.py" in rec for rec in profile.operational_recommendations))

    def test_corrupt_meta_reflection_fails_soft(self) -> None:
        target = self.context.profile.meta_reflection_file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{ not valid json", encoding="utf-8")

        self.assertIsNone(self.reflector.load())
        # build_profile con meta None no rompe y deja un profile vacio de recomendaciones.
        profile = self.engine.build_profile([], [], [], None)
        self.assertIsInstance(profile, LearningProfile)
        self.assertEqual(profile.operational_recommendations, ())


if __name__ == "__main__":
    unittest.main()
