from __future__ import annotations

import unittest

from nexo import http_contracts


class HttpContractsPublicSymbolsTests(unittest.TestCase):
    """NX-20: la superficie estable de http_contracts es publica.

    Los alias privados deprecados (`_MAX_BODY_BYTES`, `_MAX_FIELD_CHARS`,
    `_redact_base_url`) tenian cero consumidores y se eliminaron. Los limites
    de rate-limit, que antes eran privados-pero-importados-cross-module
    (`transport.py`), se promovieron a publicos. Este test es fail-closed:
    falla si un alias privado reaparece o si un nombre publico desaparece,
    para que no vuelva la dependencia cross-domain sobre simbolos privados.
    """

    REMOVED_PRIVATE_ALIASES = (
        "_MAX_BODY_BYTES",
        "_MAX_FIELD_CHARS",
        "_redact_base_url",
        "_RATE_LIMIT_WINDOW_SECONDS",
        "_RATE_LIMIT_MAX_REQUESTS",
    )

    REQUIRED_PUBLIC_NAMES = (
        "MAX_BODY_BYTES",
        "MAX_FIELD_CHARS",
        "RATE_LIMIT_WINDOW_SECONDS",
        "RATE_LIMIT_MAX_REQUESTS",
        "redact_base_url",
    )

    def test_deprecated_private_aliases_are_gone(self) -> None:
        for name in self.REMOVED_PRIVATE_ALIASES:
            self.assertFalse(
                hasattr(http_contracts, name),
                f"el simbolo privado deprecado {name} reaparecio en http_contracts",
            )

    def test_public_names_are_present(self) -> None:
        for name in self.REQUIRED_PUBLIC_NAMES:
            self.assertTrue(
                hasattr(http_contracts, name),
                f"falta el nombre publico {name} en http_contracts",
            )

    def test_public_values_preserved(self) -> None:
        self.assertEqual(http_contracts.MAX_BODY_BYTES, 65_536)
        self.assertEqual(http_contracts.MAX_FIELD_CHARS, 2_048)
        self.assertEqual(http_contracts.RATE_LIMIT_WINDOW_SECONDS, 1.0)
        self.assertEqual(http_contracts.RATE_LIMIT_MAX_REQUESTS, 200)


if __name__ == "__main__":
    unittest.main()
