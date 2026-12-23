from __future__ import annotations

import unittest

from nexo.structured_outputs import StructuredOutputParser


class StructuredOutputsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = StructuredOutputParser()

    def test_parse_json_patch_output(self) -> None:
        response = (
            "```json\n"
            "{"
            '"type":"debug_fix",'
            '"diagnosis":"bug",'
            '"root_cause":"typo",'
            '"evidence":[{"path":"chatbot/router.py"}],'
            '"changes":[{"operation":"replace","path":"chatbot/router.py","content":"print(1)\\n"}],'
            '"verification_steps":["python -m unittest -v"],'
            '"risk_level":"medium"'
            "}\n"
            "```"
        )

        parsed = self.parser.parse_patch_output(response)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.changes[0].operation, "replace")
        self.assertEqual(parsed.evidence[0].path, "chatbot/router.py")

    def test_parse_json_review_output(self) -> None:
        response = (
            "```json\n"
            "{"
            '"type":"review",'
            '"findings":[{"severity":"high","path":"chatbot/storage.py","line":12,"summary":"riesgo","recommendation":"agregar test"}],'
            '"evidence":[{"path":"chatbot/storage.py"}],'
            '"tests_or_validation":["tests/test_storage.py"],'
            '"conclusion":"hay riesgo"'
            "}\n"
            "```"
        )

        parsed = self.parser.parse_review_output(response)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.findings[0].path, "chatbot/storage.py")
        self.assertEqual(parsed.tests_or_validation, ("tests/test_storage.py",))

    def test_fallback_from_markdown_keeps_legacy_path_blocks(self) -> None:
        response = "```python path=chatbot/router.py\nprint('ok')\n```"

        parsed = self.parser.fallback_from_markdown(response)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.paths, ("chatbot/router.py",))


if __name__ == "__main__":
    unittest.main()
