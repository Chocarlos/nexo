from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from nexo.patcher_paths import (
    canonical_relative_path,
    clean_path,
    path_from_block,
    path_key,
    relative_or_raw,
    security_clean_path,
)
from nexo.project_context import ProjectContextManager


class PatcherPathCleaningTests(unittest.TestCase):
    def test_clean_path_strips_quotes_and_backticks(self) -> None:
        self.assertEqual(clean_path("  `app/router.py` "), "app/router.py")
        self.assertEqual(clean_path('"app/x.py"'), "app/x.py")
        self.assertEqual(clean_path("'app/x.py'"), "app/x.py")

    def test_security_clean_path_normalizes_backslashes(self) -> None:
        self.assertEqual(security_clean_path("app\\pkg\\mod.py"), "app/pkg/mod.py")
        self.assertEqual(security_clean_path("  `a\\b` "), "a/b")

    def test_path_key_respects_case_sensitivity(self) -> None:
        self.assertEqual(path_key("App/Router.py", case_sensitive_paths=True), "App/Router.py")
        self.assertEqual(path_key("App/Router.py", case_sensitive_paths=False), "app/router.py")
        self.assertEqual(path_key("a\\b", case_sensitive_paths=True), "a/b")


class CanonicalRelativePathTests(unittest.TestCase):
    def setUp(self) -> None:
        # Temp del sistema (fuera del repo) + marcador .git para que
        # ProjectContextManager tome ESTE dir como raiz y no auto-detecte el repo
        # que engloba; asi las rutas "fuera" son genuinamente externas.
        root = Path(tempfile.mkdtemp())
        (root / ".git").mkdir()
        (root / "app").mkdir()
        (root / "app" / "router.py").write_text("x\n", encoding="utf-8")
        self.root = root
        self.ctx = ProjectContextManager(root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_valid_relative_path_is_canonicalized(self) -> None:
        self.assertEqual(canonical_relative_path(self.ctx, "app\\router.py"), "app/router.py")
        self.assertEqual(canonical_relative_path(self.ctx, "`app/router.py`"), "app/router.py")

    def test_empty_path_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            canonical_relative_path(self.ctx, "  `` ")
        self.assertIn("vacia", str(ctx.exception))

    def test_traversal_outside_project_is_rejected(self) -> None:
        # Defensa en profundidad: una ruta que resuelve FUERA del root se rechaza
        # (resolve_path es la barrera primaria; el relative_to de
        # canonical_relative_path es la red secundaria). Cualquiera de las dos que
        # dispare deja el mensaje con "proyecto".
        with self.assertRaises(ValueError) as ctx:
            canonical_relative_path(self.ctx, "../../etc/passwd")
        self.assertIn("proyecto", str(ctx.exception))

    def test_absolute_path_outside_project_is_rejected(self) -> None:
        outside = self.root.parent / "outside.py"
        with self.assertRaises(ValueError) as ctx:
            canonical_relative_path(self.ctx, str(outside))
        self.assertIn("proyecto", str(ctx.exception))


class RelativeOrRawTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / ".git").mkdir()
        (root / "pkg").mkdir()
        (root / "pkg" / "mod.py").write_text("x\n", encoding="utf-8")
        self.root = root
        self.ctx = ProjectContextManager(root, ".chatbot_data")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_valid_path_returns_relative(self) -> None:
        self.assertEqual(relative_or_raw(self.ctx, "pkg\\mod.py"), "pkg/mod.py")

    def test_path_outside_returns_empty(self) -> None:
        # relative_or_raw es best-effort: una ruta fuera devuelve "" (no lanza).
        self.assertEqual(relative_or_raw(self.ctx, "../../secret.py"), "")


class PathFromBlockTests(unittest.TestCase):
    def _match(self, text: str) -> re.Match[str]:
        m = re.search(r"```", text)
        assert m is not None
        return m

    def test_info_path_wins(self) -> None:
        text = "```python path=app/router.py\ncode\n```"
        self.assertEqual(path_from_block(self._match(text), text, "python path=app/router.py", "code"), "app/router.py")

    def test_inline_comment_path_used_when_no_info(self) -> None:
        code = "# path: app/service.py\nprint('x')"
        text = "```\n" + code + "\n```"
        self.assertEqual(path_from_block(self._match(text), text, "", code), "app/service.py")

    def test_preceding_text_path_used_as_fallback(self) -> None:
        text = "Actualiza el archivo: app/legacy.py\n```\ncode\n```"
        match = re.search(r"```", text)
        assert match is not None
        self.assertEqual(path_from_block(match, text, "", "code"), "app/legacy.py")

    def test_no_path_returns_empty(self) -> None:
        text = "```\njust code\n```"
        self.assertEqual(path_from_block(self._match(text), text, "", "just code"), "")


if __name__ == "__main__":
    unittest.main()
