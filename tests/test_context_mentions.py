"""Tests for @-mention parsing and resolution (GAP-NEXO-002)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.context_items import ContextKind, ExtractionStatus
from nexo.context_mentions import (
    ContextMentionResolver,
    lookup_symbols,
    parse_mentions,
    strip_mentions,
)
from nexo.inventory import ChunkReference, IndexFileEntry
from nexo.project_context import ProjectContextManager


def make_chunk(label: str, file_path: str, start: int, end: int, kind: str = "function") -> ChunkReference:
    return ChunkReference(
        chunk_id=f"c_{label}",
        file_path=file_path,
        start_line=start,
        end_line=end,
        kind=kind,
        label=label,
        summary=f"resumen de {label}",
        keywords=[],
        dependencies=[],
        chunk_file="",
    )


def make_entry(path: str, chunks: list[ChunkReference]) -> IndexFileEntry:
    return IndexFileEntry(
        path=path,
        size_kb=0.1,
        mtime=0,
        encoding="utf-8",
        score=1.0,
        importance="medium",
        type="module",
        category="source",
        summary="",
        keywords=[],
        dependencies=[],
        chunk_refs=list(chunks),
    )


class TestParser(unittest.TestCase):
    def test_parses_all_kinds_with_aliases(self) -> None:
        sel = parse_mentions("a @file:x.py b @dir:src c @sym:foo d @diff e @current f @folder:lib")
        kinds = [(s.kind, s.locator) for s in sel.specs]
        self.assertIn((ContextKind.FILE.value, "x.py"), kinds)
        self.assertIn((ContextKind.FOLDER.value, "src"), kinds)
        self.assertIn((ContextKind.SYMBOL.value, "foo"), kinds)
        self.assertIn((ContextKind.DIFF.value, ""), kinds)
        self.assertIn(("current", ""), kinds)
        self.assertIn((ContextKind.FOLDER.value, "lib"), kinds)

    def test_dedup(self) -> None:
        sel = parse_mentions("@file:x.py @file:x.py")
        self.assertEqual(len(sel.specs), 1)

    def test_strip_mentions(self) -> None:
        cleaned = strip_mentions("arregla @file:a.py y revisa @symbol:foo ahora")
        self.assertNotIn("@file", cleaned)
        self.assertNotIn("@symbol", cleaned)
        self.assertIn("arregla", cleaned)
        self.assertIn("revisa", cleaned)

    def test_lookup_ranking_exact_first(self) -> None:
        entries = [
            make_entry("a.py", [make_chunk("foobar", "a.py", 1, 2)]),
            make_entry("b.py", [make_chunk("foo", "b.py", 1, 2)]),
        ]
        hits = lookup_symbols(entries, "foo")
        self.assertEqual(hits[0].name, "foo")  # exact before substring


class MentionResolverBaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        target = self.ctx.root_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


class TestFileFolder(MentionResolverBaseTest):
    def test_file_resolved(self) -> None:
        self._write("a.py", "print('x')\n")
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("mira @file:a.py")
        self.assertEqual(len(bundle.items), 1)
        self.assertEqual(bundle.items[0].kind, ContextKind.FILE.value)
        self.assertEqual(bundle.items[0].extraction_status, ExtractionStatus.EXTRACTED.value)

    def test_file_path_hint(self) -> None:
        self._write("pkg/core.py", "x = 1\n")
        entries = [make_entry("pkg/core.py", [])]
        resolver = ContextMentionResolver(self.ctx, symbol_entries=entries)
        bundle, _ = resolver.resolve("@file:core.py")
        self.assertEqual(bundle.items[0].path, "pkg/core.py")

    def test_file_traversal_rejected(self) -> None:
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("@file:../outside.txt")
        item = bundle.items[0]
        self.assertEqual(item.extraction_status, ExtractionStatus.FAILED.value)
        self.assertIn("rechazada", item.metadata.get("error", ""))

    def test_file_missing(self) -> None:
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("@file:nope.py")
        item = bundle.items[0]
        self.assertEqual(item.extraction_status, ExtractionStatus.FAILED.value)
        self.assertIn("inexistente", item.metadata.get("error", ""))

    def test_folder_resolved(self) -> None:
        self._write("src/a.py", "a")
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("@folder:src")
        self.assertEqual(bundle.items[0].kind, ContextKind.FOLDER.value)


class TestSymbol(MentionResolverBaseTest):
    def test_symbol_resolved_with_preview(self) -> None:
        self._write("a.py", "def mi_func():\n    return 1\n# fin\n")
        entries = [make_entry("a.py", [make_chunk("mi_func", "a.py", 1, 2)])]
        resolver = ContextMentionResolver(self.ctx, symbol_entries=entries)
        bundle, _ = resolver.resolve("@symbol:mi_func")
        item = bundle.items[0]
        self.assertEqual(item.kind, ContextKind.SYMBOL.value)
        self.assertEqual(item.path, "a.py")
        self.assertEqual(item.symbol_range, (1, 2))
        self.assertIn("mi_func", item.sanitized_preview)

    def test_symbol_ambiguous_warns(self) -> None:
        entries = [
            make_entry("a.py", [make_chunk("dup", "a.py", 1, 2)]),
            make_entry("b.py", [make_chunk("dup", "b.py", 1, 2)]),
        ]
        resolver = ContextMentionResolver(self.ctx, symbol_entries=entries)
        bundle, _ = resolver.resolve("@symbol:dup")
        self.assertTrue(bundle.items[0].metadata.get("ambiguous"))
        self.assertGreaterEqual(len(bundle.items[0].metadata.get("candidates", [])), 2)

    def test_symbol_not_found_unsupported(self) -> None:
        resolver = ContextMentionResolver(self.ctx, symbol_entries=[])
        bundle, _ = resolver.resolve("@symbol:inexistente")
        self.assertEqual(bundle.items[0].extraction_status, ExtractionStatus.UNSUPPORTED.value)


class TestDiffCurrent(MentionResolverBaseTest):
    def test_diff_without_provider_unsupported(self) -> None:
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("@diff")
        self.assertEqual(bundle.items[0].extraction_status, ExtractionStatus.FAILED.value)

    def test_diff_with_provider(self) -> None:
        resolver = ContextMentionResolver(self.ctx, diff_provider=lambda: "--- a\n+++ b\n+x\n")
        bundle, _ = resolver.resolve("@diff")
        self.assertEqual(bundle.items[0].kind, ContextKind.DIFF.value)

    def test_current_without_provider(self) -> None:
        resolver = ContextMentionResolver(self.ctx)
        bundle, _ = resolver.resolve("@current")
        self.assertEqual(bundle.items[0].extraction_status, ExtractionStatus.FAILED.value)

    def test_current_with_provider(self) -> None:
        self._write("cur.py", "y = 2\n")
        resolver = ContextMentionResolver(self.ctx, current_provider=lambda: "cur.py")
        bundle, _ = resolver.resolve("@current")
        self.assertEqual(bundle.items[0].kind, ContextKind.FILE.value)


class TestEndToEnd(MentionResolverBaseTest):
    def test_bundle_and_chips(self) -> None:
        self._write("a.py", "def mi_func():\n    return 1\n")
        self._write("src/b.py", "b")
        entries = [make_entry("a.py", [make_chunk("mi_func", "a.py", 1, 2)])]
        resolver = ContextMentionResolver(self.ctx, symbol_entries=entries)
        bundle, cleaned = resolver.resolve("arregla @file:a.py y @folder:src luego @symbol:mi_func")
        self.assertEqual(len(bundle.items), 3)
        self.assertEqual(len(bundle.chips()), 3)
        self.assertIn("arregla", cleaned)
        self.assertNotIn("@file", cleaned)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
