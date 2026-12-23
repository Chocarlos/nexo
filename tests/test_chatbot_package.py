from __future__ import annotations

import importlib
import sys
import types
import unittest


class TestNexoPackageImport(unittest.TestCase):
    def test_package_is_importable(self) -> None:
        import nexo

        self.assertIsInstance(nexo, types.ModuleType)

    def test_package_has_docstring(self) -> None:
        import nexo

        self.assertIsNotNone(nexo.__doc__)
        self.assertGreater(len(nexo.__doc__.strip()), 0)

    def test_package_docstring_content(self) -> None:
        import nexo

        self.assertIn("nexo", nexo.__doc__.lower())

    def test_package_name_is_nexo(self) -> None:
        import nexo

        self.assertEqual(nexo.__name__, "nexo")

    def test_package_has_file_attribute(self) -> None:
        import nexo

        self.assertIsNotNone(nexo.__file__)

    def test_package_has_path_attribute(self) -> None:
        import nexo

        self.assertTrue(hasattr(nexo, "__path__"))

    def test_package_importable_via_importlib(self) -> None:
        mod = importlib.import_module("nexo")
        self.assertIsNotNone(mod)

    def test_package_already_in_sys_modules_after_import(self) -> None:
        import nexo  # noqa: F401

        self.assertIn("nexo", sys.modules)

    def test_package_spec_is_present(self) -> None:
        import nexo

        self.assertIsNotNone(nexo.__spec__)

    def test_package_spec_name_matches(self) -> None:
        import nexo

        self.assertEqual(nexo.__spec__.name, "nexo")


if __name__ == "__main__":
    unittest.main()
