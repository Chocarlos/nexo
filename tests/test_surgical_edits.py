"""Ola B: parser, matcher tolerante y materializacion de bloques SEARCH/REPLACE (modulo puro)."""

from __future__ import annotations

import unittest

from nexo.surgical_edits import (
    SurgicalBlock,
    SurgicalEditError,
    apply_edit,
    has_surgical_markers,
    materialize_blocks,
    parse_surgical_blocks,
)

SOURCE = """def foo(x):
    y = x + 1
    return y


def bar():
    return 1
"""


def _block(path: str, search: str, replace: str, **extra) -> str:
    return f"path={path}\n<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


class ParserTests(unittest.TestCase):
    def test_parses_single_block_with_path_line(self) -> None:
        parsed = parse_surgical_blocks("Cambio:\n" + _block("mod.py", "a = 1\n", "a = 2\n"))

        self.assertEqual(parsed.errors, ())
        self.assertEqual(len(parsed.blocks), 1)
        block = parsed.blocks[0]
        self.assertEqual((block.path, block.search, block.replace), ("mod.py", "a = 1\n", "a = 2\n"))

    def test_path_inside_fence_info_and_before_fence(self) -> None:
        inside = "```python path=pkg/mod.py\n<<<<<<< SEARCH\na = 1\n=======\na = 2\n>>>>>>> REPLACE\n```\n"
        before = "pkg/mod.py\n```python\n<<<<<<< SEARCH\na = 1\n=======\na = 2\n>>>>>>> REPLACE\n```\n"
        header = "```python\npath=pkg/mod.py\n<<<<<<< SEARCH\na = 1\n=======\na = 2\n>>>>>>> REPLACE\n```\n"

        for text in (inside, before, header):
            with self.subTest(text=text[:30]):
                parsed = parse_surgical_blocks(text)
                self.assertEqual(parsed.errors, ())
                self.assertEqual([b.path for b in parsed.blocks], ["pkg/mod.py"])

    def test_second_block_inherits_path_when_adjacent(self) -> None:
        text = (
            "path=mod.py\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n\n"
            "<<<<<<< SEARCH\nc\n=======\nd\n>>>>>>> REPLACE\n"
        )

        parsed = parse_surgical_blocks(text)

        self.assertEqual([b.path for b in parsed.blocks], ["mod.py", "mod.py"])

    def test_block_without_path_is_an_error(self) -> None:
        parsed = parse_surgical_blocks(
            "Hola, esto es prosa sin ruta.\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n"
        )

        self.assertEqual(parsed.blocks, ())
        self.assertIn("sin ruta", parsed.errors[0])

    def test_unclosed_block_is_reported(self) -> None:
        parsed = parse_surgical_blocks("path=mod.py\n<<<<<<< SEARCH\na\n=======\nb\n")

        self.assertEqual(parsed.blocks, ())
        self.assertIn("mal formado", parsed.errors[0])

    def test_missing_divider_is_reported(self) -> None:
        parsed = parse_surgical_blocks("path=mod.py\n<<<<<<< SEARCH\na\n>>>>>>> REPLACE\n")

        self.assertEqual(parsed.blocks, ())
        self.assertIn("=======", parsed.errors[0])

    def test_operation_and_new_path_headers(self) -> None:
        text = "path=old.py\noperation: rename\nnew_path=new.py\n<<<<<<< SEARCH\n=======\n>>>>>>> REPLACE\n"

        parsed = parse_surgical_blocks(text)

        self.assertEqual(parsed.errors, ())
        self.assertEqual((parsed.blocks[0].operation, parsed.blocks[0].new_path), ("rename", "new.py"))

    def test_unknown_operation_is_rejected(self) -> None:
        parsed = parse_surgical_blocks(
            "path=a.py\noperation: explotar\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n"
        )

        self.assertEqual(parsed.blocks, ())
        self.assertIn("explotar", parsed.errors[0])

    def test_crlf_response_is_normalized(self) -> None:
        parsed = parse_surgical_blocks(
            "path=a.py\r\n<<<<<<< SEARCH\r\nx = 1\r\n=======\r\nx = 2\r\n>>>>>>> REPLACE\r\n"
        )

        self.assertEqual(parsed.blocks[0].search, "x = 1\n")
        self.assertEqual(parsed.blocks[0].replace, "x = 2\n")

    def test_has_surgical_markers(self) -> None:
        self.assertTrue(has_surgical_markers("x\n<<<<<<< SEARCH\n"))
        self.assertFalse(has_surgical_markers("```python path=a.py\nprint(1)\n```"))


class MatcherTests(unittest.TestCase):
    def test_exact_match_replaces_only_the_block(self) -> None:
        result = apply_edit(SOURCE, "    y = x + 1\n    return y\n", "    return x + 2\n", path="mod.py")

        self.assertEqual(result.level, "exacto")
        self.assertEqual(result.text, "def foo(x):\n    return x + 2\n\n\ndef bar():\n    return 1\n")
        self.assertEqual((result.start_line, result.end_line), (2, 3))

    def test_deleting_lines_with_empty_replace(self) -> None:
        result = apply_edit(SOURCE, "    y = x + 1\n", "", path="mod.py")

        self.assertEqual(result.text.splitlines()[:3], ["def foo(x):", "    return y", ""])

    def test_ambiguous_exact_match_is_rejected_with_lines(self) -> None:
        text = "a = 1\nprint(a)\n\nb = 2\nprint(a)\n"

        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(text, "print(a)\n", "print(b)\n", path="mod.py")

        message = str(ctx.exception)
        self.assertIn("ambiguo", message)
        self.assertIn("2, 5", message)

    def test_normalized_match_ignores_whitespace_and_reindents(self) -> None:
        # El modelo copio sin indentacion y con espacios distintos.
        result = apply_edit(SOURCE, "y = x +  1\nreturn y\n", "y = x + 10\nreturn y\n", path="mod.py")

        self.assertEqual(result.level, "normalizado")
        self.assertIn("    y = x + 10\n    return y\n", result.text)

    def test_over_indented_search_is_dedented_in_replace(self) -> None:
        result = apply_edit(SOURCE, "        y = x + 1\n        return y\n", "        return x\n", path="mod.py")

        self.assertEqual(result.level, "normalizado")
        self.assertIn("def foo(x):\n    return x\n", result.text)

    def test_fuzzy_match_accepts_small_typo(self) -> None:
        result = apply_edit(
            SOURCE, "def foo(x):\n    y = x+1\n    return y\n", "def foo(x):\n    return x\n", path="mod.py"
        )

        self.assertEqual(result.level, "aproximado")
        self.assertGreaterEqual(result.score, 0.85)
        self.assertTrue(result.text.startswith("def foo(x):\n    return x\n"))

    def test_fuzzy_ambiguity_is_rejected(self) -> None:
        text = "x = compute(1)\nlog('start')\ny = x + 1\n\n\nx = compute(1)\nlog('start')\ny = x + 2\n"

        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(text, "x = compute(1)\nlog('start')\ny = x + 3\n", "y = 0\n", path="mod.py")

        self.assertIn("ambiguo", str(ctx.exception))

    def test_short_search_never_matches_fuzzily(self) -> None:
        # `return 999` vs `return 1` puntuaria ~0.9: con tan poco contexto no se tolera.
        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(SOURCE, "def bar():\n    return 999\n", "def bar():\n    return 2\n", path="mod.py")

        self.assertIn("SEARCH no coincide", str(ctx.exception))

    def test_no_match_gives_rich_error_with_real_lines(self) -> None:
        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(SOURCE, "def bar():\n    return 999\n", "def bar():\n    return 2\n", path="mod.py")

        message = str(ctx.exception)
        self.assertIn("SEARCH no coincide", message)
        self.assertIn("Lineas reales mas parecidas", message)
        self.assertIn("return 1", message)  # lineas reales del archivo
        self.assertIn("   7 |", message)  # con numero de linea
        self.assertIn("path=<ruta>", message)  # sugerencia de fallback

    def test_no_match_without_similar_lines_says_so(self) -> None:
        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(SOURCE, "zzzz qqqq wwww\neeee rrrr tttt\n", "x\n", path="mod.py")

        self.assertIn("No hay lineas parecidas", str(ctx.exception))

    def test_snippet_can_be_suppressed_for_sensitive_paths(self) -> None:
        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(SOURCE, "def bar():\n    return 999\n", "x\n", path=".env", show_snippet=False)

        message = str(ctx.exception)
        self.assertIn("ruta sensible", message)
        self.assertNotIn("return 1", message)

    def test_snippet_is_redacted(self) -> None:
        text = "TOKEN = 'abc'\nvalor = 1\n"

        with self.assertRaises(SurgicalEditError) as ctx:
            apply_edit(
                text, "TOKEN = 'abd'\nvalor = 2\n", "x\n", path="cfg.py", redact=lambda s: s.replace("abc", "[X]")
            )

        self.assertNotIn("abc", str(ctx.exception))

    def test_edit_at_eof_without_trailing_newline_preserves_it(self) -> None:
        result = apply_edit("a = 1\nb = 2", "b = 2\n", "b = 3\nc = 4\n", path="mod.py")

        self.assertEqual(result.text, "a = 1\nb = 3\nc = 4")

    def test_blank_only_search_is_rejected(self) -> None:
        with self.assertRaises(SurgicalEditError):
            apply_edit(SOURCE, "\n\n", "x\n", path="mod.py")

    def test_empty_search_is_rejected_by_apply_edit(self) -> None:
        with self.assertRaises(SurgicalEditError):
            apply_edit(SOURCE, "", "x\n", path="mod.py")

    def test_form_feed_in_file_is_not_treated_as_a_line_break(self) -> None:
        text = "a = 1\n\x0c\nb = 2\n"

        result = apply_edit(text, "b = 2\n", "b = 3\n", path="mod.py")

        self.assertEqual(result.text, "a = 1\n\x0c\nb = 3\n")


class MaterializeTests(unittest.TestCase):
    def _run(self, blocks, files: dict[str, str | None]):
        return materialize_blocks(blocks, read_text=lambda path: files.get(path))

    def test_sequential_blocks_apply_in_order_on_the_same_file(self) -> None:
        blocks = [
            SurgicalBlock("mod.py", "    return 1\n", "    return 2\n", line=1),
            SurgicalBlock("mod.py", "    return y\n", "    return y + 1\n", line=5),
        ]

        outcome = self._run(blocks, {"mod.py": SOURCE})

        self.assertEqual(outcome.errors, ())
        self.assertEqual(len(outcome.files), 1)
        self.assertEqual(outcome.files[0].operation, "replace")
        self.assertIn("return 2", outcome.files[0].content)
        self.assertIn("return y + 1", outcome.files[0].content)

    def test_create_new_file_with_empty_search(self) -> None:
        outcome = self._run([SurgicalBlock("nuevo.py", "", "x = 1\n")], {})

        self.assertEqual(outcome.errors, ())
        self.assertEqual((outcome.files[0].operation, outcome.files[0].content), ("create", "x = 1\n"))

    def test_empty_search_on_existing_file_is_rejected(self) -> None:
        outcome = self._run([SurgicalBlock("mod.py", "", "x = 1\n")], {"mod.py": SOURCE})

        self.assertEqual(outcome.files, ())
        self.assertIn("SEARCH vacio", outcome.errors[0])

    def test_explicit_create_on_existing_file_is_rejected(self) -> None:
        outcome = self._run([SurgicalBlock("mod.py", "", "x\n", operation="create")], {"mod.py": SOURCE})

        self.assertIn("ya existe", outcome.errors[0])

    def test_edit_of_missing_file_is_rejected(self) -> None:
        outcome = self._run([SurgicalBlock("falta.py", "a\n", "b\n")], {})

        self.assertIn("no existe el archivo", outcome.errors[0])

    def test_delete_and_rename(self) -> None:
        delete = self._run([SurgicalBlock("mod.py", "", "", operation="delete")], {"mod.py": SOURCE})
        rename = self._run(
            [SurgicalBlock("mod.py", "", "", operation="rename", new_path="otro.py")], {"mod.py": SOURCE}
        )

        self.assertEqual((delete.files[0].operation, delete.files[0].content), ("delete", ""))
        self.assertEqual(
            (rename.files[0].operation, rename.files[0].new_path, rename.files[0].content), ("rename", "otro.py", "")
        )

    def test_rename_with_edits_keeps_edited_content(self) -> None:
        block = SurgicalBlock("mod.py", "    return 1\n", "    return 2\n", operation="rename", new_path="otro.py")

        outcome = self._run([block], {"mod.py": SOURCE})

        self.assertIn("return 2", outcome.files[0].content)

    def test_delete_with_content_is_rejected(self) -> None:
        outcome = self._run([SurgicalBlock("mod.py", "a\n", "b\n", operation="delete")], {"mod.py": SOURCE})

        self.assertIn("no admite contenido", outcome.errors[0])

    def test_noop_block_is_rejected(self) -> None:
        outcome = self._run([SurgicalBlock("mod.py", "    return 1\n", "    return 1\n")], {"mod.py": SOURCE})

        self.assertIn("no cambian nada", outcome.errors[0])

    def test_errors_from_several_files_are_all_reported(self) -> None:
        blocks = [SurgicalBlock("a.py", "zzz\n", "y\n"), SurgicalBlock("b.py", "qqq\n", "y\n")]

        outcome = self._run(blocks, {"a.py": "x\n", "b.py": "x\n"})

        self.assertEqual(len(outcome.errors), 2)

    def test_non_utf8_file_is_reported(self) -> None:
        def reader(path: str) -> str:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")

        outcome = materialize_blocks([SurgicalBlock("bin.py", "a\n", "b\n")], read_text=reader)

        self.assertIn("UTF-8", outcome.errors[0])

    def test_approximate_match_leaves_a_note(self) -> None:
        block = SurgicalBlock(
            "mod.py", "def foo(x):\n    y = x+1\n    return y\n", "def foo(x):\n    return x\n", line=3
        )

        outcome = self._run([block], {"mod.py": SOURCE})

        self.assertEqual(outcome.errors, ())
        self.assertIn("aproximada", outcome.files[0].notes[0])


if __name__ == "__main__":
    unittest.main()
