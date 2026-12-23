from __future__ import annotations

import unittest

from nexo.command_catalog import PUBLIC_COMMAND_CATALOG
from nexo.intent_classifier import IntentClassifier, IntentKind, classify_for_mission_mode
from nexo.mission_mode import MissionMode


class IntentClassifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.classifier = IntentClassifier()

    def test_explicit_modes_reach_real_classifier_without_changing_model_mode(self) -> None:
        text = "corrige el bug de app.py y ejecuta tests"
        original = self.classifier.classify(text)
        for mode in MissionMode:
            with self.subTest(mode=mode):
                result = classify_for_mission_mode(self.classifier, text, mode.value)
                self.assertEqual(result.mission_mode, mode.value)
                self.assertEqual(result.mode_hint, original.mode_hint)
                self.assertEqual(
                    result.kind,
                    IntentKind.AUTONOMOUS_MISSION if mode is MissionMode.AUTONOMOUS else IntentKind.ASSISTED_ANALYSIS,
                )

    def test_mode_selector_cannot_reclassify_commands_or_approval(self) -> None:
        for text in ("/status", "/approve", "apruebo", "/reject"):
            self.assertEqual(
                classify_for_mission_mode(self.classifier, text, "AUTONOMOUS"), self.classifier.classify(text)
            )

    def test_detects_autonomous_mission_for_fix_and_tests(self) -> None:
        intent = self.classifier.classify("corrige lo necesario y deja tests pasando")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)
        self.assertEqual(intent.mode_hint, "depuracion")
        self.assertEqual(intent.reasoning_effort, "high")

    def test_detects_autonomous_mission_for_complete_implementation(self) -> None:
        intent = self.classifier.classify("implementa esto completo")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)

    def test_detects_assisted_analysis(self) -> None:
        intent = self.classifier.classify("revisa este modulo")

        self.assertEqual(intent.kind, IntentKind.ASSISTED_ANALYSIS)

    def test_detects_simple_answer(self) -> None:
        intent = self.classifier.classify("explicame que hace este archivo")

        self.assertEqual(intent.kind, IntentKind.SIMPLE_ANSWER)

    def test_detects_approval_response(self) -> None:
        intent = self.classifier.classify("apruebo")

        self.assertEqual(intent.kind, IntentKind.APPROVAL_RESPONSE)

    def test_detects_minimal_control_commands(self) -> None:
        for command in ("/status", "/cancel", "/approve", "/deny", "/effort high", "/doctor"):
            with self.subTest(command=command):
                self.assertEqual(self.classifier.classify(command).kind, IntentKind.CONTROL_REQUEST)

    def test_detects_every_catalog_command_as_control(self) -> None:
        for descriptor in PUBLIC_COMMAND_CATALOG:
            with self.subTest(command=descriptor.name):
                self.assertEqual(
                    self.classifier.classify(descriptor.usage).kind,
                    IntentKind.CONTROL_REQUEST,
                )

    def test_detects_natural_status_control(self) -> None:
        intent = self.classifier.classify("como va")

        self.assertEqual(intent.kind, IntentKind.CONTROL_REQUEST)
        self.assertEqual(intent.expected_actions, ("status",))

    def test_detects_accented_natural_status_control(self) -> None:
        for text in ("cómo va", "qué falta"):
            with self.subTest(text=text):
                intent = self.classifier.classify(text)
                self.assertEqual(intent.kind, IntentKind.CONTROL_REQUEST)
                self.assertEqual(intent.expected_actions, ("status",))

    def test_autonomous_classification_exposes_expected_actions_and_risk(self) -> None:
        intent = self.classifier.classify("corrige el runtime de jobs y deja tests pasando")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)
        self.assertTrue(intent.requires_tools)
        self.assertIn("run_tests", intent.expected_actions)
        self.assertIn("apply_patch", intent.expected_actions)

    def test_sensitive_scope_sets_risk_hint(self) -> None:
        intent = self.classifier.classify("modifica .env y valida")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)
        self.assertEqual(intent.risk_hint, "sensitive")

    def test_legacy_command_is_not_control_request(self) -> None:
        intent = self.classifier.classify("/patch")

        self.assertEqual(intent.kind, IntentKind.SIMPLE_ANSWER)
        self.assertIn("legacy", intent.reason)

    def test_dream_status_is_control_request(self) -> None:
        intent = self.classifier.classify("/dream-status")

        self.assertEqual(intent.kind, IntentKind.CONTROL_REQUEST)

    def test_analysis_request_exposes_retrieve_context_action(self) -> None:
        intent = self.classifier.classify("analiza el modulo de autenticacion y dime los riesgos")

        self.assertEqual(intent.kind, IntentKind.ASSISTED_ANALYSIS)
        self.assertIn("retrieve_context", intent.expected_actions)

    def test_filesystem_requests_expose_real_tool_actions(self) -> None:
        cases = {
            "lee README.md": "read_file",
            "busca el archivo config.py": "search_files",
            "busca mis archivos en la computadora": "search_files",
            "lista la carpeta chatbot": "list_dir",
        }

        for text, expected_action in cases.items():
            with self.subTest(text=text):
                intent = self.classifier.classify(text)
                self.assertEqual(intent.kind, IntentKind.ASSISTED_ANALYSIS)
                self.assertTrue(intent.requires_tools)
                self.assertIn(expected_action, intent.expected_actions)

    def test_conceptual_questions_do_not_force_filesystem_tools(self) -> None:
        # R2: preguntas didacticas sobre COMO leer/listar/buscar archivos no son
        # ordenes operacionales; forzar expected_actions bloqueaba turnos
        # conversacionales legitimos en el evidence gate.
        cases = (
            "que libreria uso para leer archivos json en python?",
            "explica como leer un archivo en python",
            "como puedo listar los archivos de una carpeta con os.walk?",
            "cual es la mejor forma de buscar texto en archivos grandes?",
            "muestrame como leer un archivo en python",
            # Refutacion adversarial: la ortografia espanola estandar debe
            # encuadrar igual que la version sin signo de apertura.
            "¿Como leer un archivo en python?",
            "dame un ejemplo de como listar archivos en python",
            "quiero que me expliques como abrir un archivo en python",
        )

        for text in cases:
            with self.subTest(text=text):
                intent = self.classifier.classify(text)
                self.assertEqual(intent.kind, IntentKind.SIMPLE_ANSWER)
                self.assertFalse(intent.requires_tools)
                self.assertEqual(intent.expected_actions, ())

    def test_conceptual_framing_with_concrete_path_still_operational(self) -> None:
        # Contraparte de R2: si hay ruta concreta, la peticion sigue siendo
        # operacional aunque tenga encuadre interrogativo.
        cases = (
            "puedes leer README.md?",
            "como funciona chatbot/runtime/execution.py? leelo",
            # Refutacion adversarial: extensiones comunes fuera del set inicial.
            "como funciona setup.sh? leelo",
        )

        for text in cases:
            with self.subTest(text=text):
                intent = self.classifier.classify(text)
                self.assertEqual(intent.kind, IntentKind.ASSISTED_ANALYSIS)
                self.assertTrue(intent.requires_tools)
                self.assertIn("read_file", intent.expected_actions)

    def test_question_with_trailing_imperative_clause_is_operational(self) -> None:
        # Refutacion adversarial de R2: pregunta + orden explicita tras el "?"
        # es operacional; sin esta regla el patron natural en espanol perdia el
        # evidence gate y "como se arregla...? busca..." escalaba a mision
        # autonoma en vez de analisis asistido.
        cases = (
            "que archivos hay en la carpeta actual? listalos",
            "como esta organizado mi repo? listalo",
            "cual es el archivo mas grande del repo? encuentralo",
        )

        for text in cases:
            with self.subTest(text=text):
                intent = self.classifier.classify(text)
                self.assertEqual(intent.kind, IntentKind.ASSISTED_ANALYSIS)
                self.assertTrue(intent.requires_tools)

        escalation = self.classifier.classify("como se arregla el bug del modulo? busca en el repo")
        self.assertEqual(escalation.kind, IntentKind.ASSISTED_ANALYSIS)

    def test_autonomous_mission_with_repo_scope_sets_xhigh_effort(self) -> None:
        intent = self.classifier.classify("implementa el feature en todo el repo y deja los tests pasando")

        self.assertEqual(intent.kind, IntentKind.AUTONOMOUS_MISSION)
        self.assertEqual(intent.reasoning_effort, "xhigh")


if __name__ == "__main__":
    unittest.main()
