from __future__ import annotations

import unittest
from pathlib import Path

from nexo.chunker import ProjectChunker


class ProjectChunkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunker = ProjectChunker()

    def test_python_chunker_splits_class_methods_and_top_level(self) -> None:
        content = "class Service:\n    def run(self):\n        return 1\n\ndef helper():\n    return 2\n"

        chunks = self.chunker.chunk(path=Path("service.py"), content=content, dependencies=["json"])

        # La clase produce un chunk de clase + un chunk por metodo, ademas de la
        # funcion top-level. El metodo ya NO queda enterrado en el chunk de clase.
        self.assertEqual(
            [chunk.label for chunk in chunks],
            ["class Service", "method Service.run", "function helper"],
        )
        self.assertEqual(chunks[0].start_line, 1)
        self.assertEqual(chunks[1].start_line, 2)
        self.assertEqual(chunks[2].start_line, 5)

    def test_method_chunk_carries_structural_metadata(self) -> None:
        content = (
            'class Service:\n    """Doc de clase."""\n    def run(self, x):\n        """Ejecuta."""\n        return x\n'
        )

        chunks = self.chunker.chunk(path=Path("svc.py"), content=content, dependencies=[])
        method = next(c for c in chunks if c.kind == "method")

        self.assertEqual(method.qualified_name, "Service.run")
        self.assertEqual(method.parent, "Service")
        self.assertEqual(method.signature, "def run(self, x):")
        self.assertEqual(method.docstring, "Ejecuta.")
        self.assertIn("return x", method.content)

    def test_large_class_splits_every_method(self) -> None:
        body = "".join(f"    def m{i}(self):\n        return {i}\n" for i in range(12))
        content = f"class Big:\n{body}"

        chunks = self.chunker.chunk(path=Path("big.py"), content=content, dependencies=[])
        method_names = [c.qualified_name for c in chunks if c.kind == "method"]

        self.assertEqual(method_names, [f"Big.m{i}" for i in range(12)])
        self.assertEqual(sum(1 for c in chunks if c.kind == "class"), 1)

    def test_async_static_and_class_methods_are_chunked(self) -> None:
        content = (
            "class Worker:\n"
            "    async def fetch(self):\n"
            "        return await self._get()\n"
            "    @staticmethod\n"
            "    def util():\n"
            "        return 1\n"
            "    @classmethod\n"
            "    def make(cls):\n"
            "        return cls()\n"
        )

        chunks = self.chunker.chunk(path=Path("w.py"), content=content, dependencies=[])
        by_name = {c.qualified_name: c for c in chunks if c.kind == "method"}

        self.assertEqual(set(by_name), {"Worker.fetch", "Worker.util", "Worker.make"})
        self.assertIn("async def fetch", by_name["Worker.fetch"].signature)
        # La firma conserva el decorador (estatico / de clase).
        self.assertIn("@staticmethod", by_name["Worker.util"].signature)
        self.assertIn("@classmethod", by_name["Worker.make"].signature)

    def test_nested_classes_use_dotted_qualified_names(self) -> None:
        content = (
            "class Outer:\n"
            "    def outer_m(self):\n"
            "        return 1\n"
            "    class Inner:\n"
            "        def inner_m(self):\n"
            "            return 2\n"
        )

        chunks = self.chunker.chunk(path=Path("nested.py"), content=content, dependencies=[])
        classes = {c.qualified_name for c in chunks if c.kind == "class"}
        methods = {c.qualified_name for c in chunks if c.kind == "method"}

        self.assertEqual(classes, {"Outer", "Outer.Inner"})
        self.assertEqual(methods, {"Outer.outer_m", "Outer.Inner.inner_m"})
        inner = next(c for c in chunks if c.qualified_name == "Outer.Inner.inner_m")
        self.assertEqual(inner.parent, "Outer.Inner")

    def test_top_level_function_metadata(self) -> None:
        content = 'def helper(a, b):\n    """Suma."""\n    return a + b\n'

        chunks = self.chunker.chunk(path=Path("h.py"), content=content, dependencies=[])
        fn = next(c for c in chunks if c.kind == "function")

        self.assertEqual(fn.qualified_name, "helper")
        self.assertEqual(fn.parent, "")
        self.assertEqual(fn.signature, "def helper(a, b):")
        self.assertEqual(fn.docstring, "Suma.")

    def test_config_chunker_splits_sections(self) -> None:
        content = "[tool]\nname = 'demo'\n\n# comment\n[tool.extra]\nvalue = 1\n"

        chunks = self.chunker.chunk(path=Path("pyproject.toml"), content=content, dependencies=[])

        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual(chunks[0].kind, "section")


if __name__ == "__main__":
    unittest.main()
