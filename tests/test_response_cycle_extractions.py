"""P2-D: caracterizacion de los helpers puros extraidos de response_cycle_flow.run().

Garantizan que la extraccion preserva el comportamiento del inline previo.
"""

from __future__ import annotations

import unittest

from nexo.context_virtualizer import ContextWindow
from nexo.response_cycle_flow import context_windows_payload, final_status_and_context


class FinalStatusAndContextTests(unittest.TestCase):
    def test_pass_is_clean_completed(self) -> None:
        status, context = final_status_and_context("PASS")
        self.assertEqual(status, "completed")
        self.assertEqual(len(context), 1)
        self.assertIn("sin patch pendiente", context[0])

    def test_non_pass_is_review_warning(self) -> None:
        for validation_status in ("REVISE", "FAIL", "", "anything"):
            status, context = final_status_and_context(validation_status)
            self.assertEqual(status, "review_warning", msg=validation_status)
            self.assertIn("validacion", context[0])
            self.assertNotIn("sin patch pendiente", context[0])


class ContextWindowsPayloadTests(unittest.TestCase):
    def test_filters_unrendered_and_caps_items(self) -> None:
        windows = (
            ContextWindow(
                name="a", budget_ratio=0.5, items=tuple(f"i{n}" for n in range(10)), rendered_text="contenido"
            ),
            ContextWindow(name="b", budget_ratio=0.1, items=("y",), rendered_text=""),  # excluida: sin render
        )
        payload = context_windows_payload(windows)

        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["name"], "a")
        self.assertEqual(payload[0]["budget_ratio"], 0.5)
        self.assertEqual(len(payload[0]["items"]), 6)  # acotado a 6
        self.assertEqual(payload[0]["items"], ["i0", "i1", "i2", "i3", "i4", "i5"])

    def test_empty_input(self) -> None:
        self.assertEqual(context_windows_payload(()), ())


if __name__ == "__main__":
    unittest.main()
