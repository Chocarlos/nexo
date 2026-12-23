from __future__ import annotations

import io
import unittest
from unittest.mock import patch

from nexo.file_extraction import ExtractionStatus, FileExtractionRegistry


class _BudgetExceededExtractor:
    def try_extract(self, *_args: object, **_kwargs: object) -> object:
        raise ValueError("input_budget")


class UniversalExtractionBudgetTests(unittest.TestCase):
    def test_budget_error_of_universal_extra_degrades_to_metadata(self) -> None:
        registry = FileExtractionRegistry(extra_manager=object())
        with patch(
            "nexo.extras.universal_file_extraction.create_universal_file_extractor",
            return_value=_BudgetExceededExtractor(),
        ):
            result = registry.extract_stream(
                io.BytesIO(b"{}"),
                display_name="datos.parquet",
                mime_type="application/octet-stream",
                size_bytes=2,
                max_chars=1000,
            )
        self.assertIn("name: datos.parquet", result.text)
        self.assertEqual(result.extraction_status, ExtractionStatus.METADATA_ONLY.value)
        self.assertIn("presupuesto", result.degraded_reason or "")


if __name__ == "__main__":
    unittest.main()
