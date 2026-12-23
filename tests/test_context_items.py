"""Tests for the ContextItem contract (GAP-NEXO-001).

Covers: creation from pasted text / file / folder / diff / symbol / binary
attachment; stable hash & provenance; size and token budget; redaction before
persistence; serialization roundtrip; the credential guard; and the store.

Note: any secret-shaped value below is a synthetic, non-functional placeholder
used only to exercise redaction — never a real credential.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nexo.context_items import (
    AttachmentResolver,
    ContextBudgeter,
    ContextBundle,
    ContextItem,
    ContextItemStore,
    ContextKind,
    ExtractionStatus,
    RedactionStatus,
    new_context_id,
    redact_context_value,
)
from nexo.project_context import ProjectContextManager

# Synthetic secret-shaped token (matches the ghp_ provider pattern, not real).
FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


class ContextItemBaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()  # pin _discover_root to this dir
        self.ctx = ProjectContextManager(self.root, ".chatbot_data")
        self.resolver = AttachmentResolver(self.ctx)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> Path:
        target = self.ctx.root_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target


class TestTextAndDiff(ContextItemBaseTest):
    def test_pasted_text_clean(self) -> None:
        item = self.resolver.resolve_text("hola mundo de contexto", turn_id="t1")
        self.assertEqual(item.kind, ContextKind.TEXT.value)
        self.assertEqual(item.redaction_status, RedactionStatus.CLEAN.value)
        self.assertEqual(item.extraction_status, ExtractionStatus.EXTRACTED.value)
        self.assertGreater(item.token_estimate, 0)
        self.assertTrue(item.sha256)
        self.assertEqual(item.provenance.get("turn_id"), "t1")

    def test_pasted_text_with_secret_is_redacted(self) -> None:
        item = self.resolver.resolve_text(f"mi token es {FAKE_TOKEN} ok")
        self.assertEqual(item.redaction_status, RedactionStatus.REDACTED.value)
        self.assertGreaterEqual(item.secrets_found, 1)
        self.assertNotIn(FAKE_TOKEN, item.sanitized_preview)
        self.assertIn("REDACTED", item.sanitized_preview)

    def test_diff_item(self) -> None:
        diff = "--- a/x.py\n+++ b/x.py\n@@\n-old\n+new\n"
        item = self.resolver.resolve_diff(diff)
        self.assertEqual(item.kind, ContextKind.DIFF.value)
        self.assertEqual(item.redaction_status, RedactionStatus.CLEAN.value)

    def test_roundtrip_serialization(self) -> None:
        item = self.resolver.resolve_text("contenido", display_name="nota")
        again = ContextItem.from_dict(item.to_dict())
        self.assertEqual(again.to_dict(), item.to_dict())


class TestFileResolution(ContextItemBaseTest):
    def test_file_item_extracted(self) -> None:
        self._write("notes.txt", "una nota cualquiera")
        item = self.resolver.resolve_file("notes.txt")
        self.assertEqual(item.kind, ContextKind.FILE.value)
        self.assertEqual(item.path, "notes.txt")
        self.assertEqual(item.extraction_status, ExtractionStatus.EXTRACTED.value)
        self.assertEqual(item.redaction_status, RedactionStatus.CLEAN.value)
        self.assertTrue(item.sha256)

    def test_hash_stable_across_calls(self) -> None:
        self._write("a.py", "print('x')\n")
        first = self.resolver.resolve_file("a.py")
        second = self.resolver.resolve_file("a.py")
        self.assertEqual(first.sha256, second.sha256)
        self.assertNotEqual(first.id, second.id)  # ids are unique per resolution

    def test_file_with_secret_redacted(self) -> None:
        self._write("config_notes.txt", f"OPENAI_API_KEY={FAKE_TOKEN}\n")
        item = self.resolver.resolve_file("config_notes.txt")
        self.assertEqual(item.redaction_status, RedactionStatus.REDACTED.value)
        self.assertNotIn(FAKE_TOKEN, item.sanitized_preview)

    def test_path_traversal_rejected(self) -> None:
        outside = str(self.ctx.root_path.parent / "outside.txt")
        with self.assertRaises(ValueError):
            self.resolver.resolve_file(outside)

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.resolver.resolve_file("does_not_exist.txt")

    def test_size_limit_degrades_to_metadata(self) -> None:
        self._write("big.txt", "x" * 5000)
        resolver = AttachmentResolver(self.ctx, budgeter=ContextBudgeter(max_item_bytes=1000))
        item = resolver.resolve_file("big.txt")
        self.assertEqual(item.extraction_status, ExtractionStatus.METADATA_ONLY.value)
        self.assertEqual(item.sanitized_preview, "")

    def test_binary_attachment_metadata_only(self) -> None:
        self._write("report.pdf", "%PDF-1.4 fake")
        item = self.resolver.resolve_file("report.pdf")
        self.assertEqual(item.kind, ContextKind.PDF.value)
        self.assertEqual(item.extraction_status, ExtractionStatus.UNSUPPORTED.value)
        self.assertEqual(item.sanitized_preview, "")


class TestCredentialGuard(ContextItemBaseTest):
    def test_sensitive_env_blocked_by_default(self) -> None:
        self._write(".env", f"SECRET={FAKE_TOKEN}\n")
        item = self.resolver.resolve_file(".env")
        self.assertEqual(item.redaction_status, RedactionStatus.BLOCKED.value)
        self.assertTrue(item.requires_approval)
        self.assertEqual(item.sanitized_preview, "")
        self.assertNotIn(FAKE_TOKEN, json.dumps(item.to_dict()))

    def test_sensitive_env_allowed_with_optin_is_redacted(self) -> None:
        self._write(".env", f"SECRET={FAKE_TOKEN}\n")
        item = self.resolver.resolve_file(".env", allow_sensitive=True)
        self.assertEqual(item.redaction_status, RedactionStatus.REDACTED.value)
        self.assertEqual(item.extraction_status, ExtractionStatus.EXTRACTED.value)
        self.assertNotIn(FAKE_TOKEN, item.sanitized_preview)


class TestFolderAndSymbol(ContextItemBaseTest):
    def test_folder_listing(self) -> None:
        self._write("src/a.py", "a")
        self._write("src/b.py", "b")
        item = self.resolver.resolve_folder("src")
        self.assertEqual(item.kind, ContextKind.FOLDER.value)
        self.assertEqual(item.extraction_status, ExtractionStatus.METADATA_ONLY.value)
        self.assertGreaterEqual(int(item.metadata.get("entry_count", 0)), 2)
        self.assertIn("a.py", item.sanitized_preview)

    def test_symbol_metadata(self) -> None:
        item = self.resolver.resolve_symbol("my_func", path="src/a.py", line_range=(1, 10))
        self.assertEqual(item.kind, ContextKind.SYMBOL.value)
        self.assertEqual(item.uri, "src/a.py::my_func")
        self.assertEqual(item.symbol_range, (1, 10))


class TestBundleAndBudget(ContextItemBaseTest):
    def test_bundle_totals_and_refs(self) -> None:
        a = self.resolver.resolve_text("alpha", display_name="a")
        b = self.resolver.resolve_text("beta", display_name="b")
        bundle = ContextBundle.create((a, b))
        self.assertEqual(bundle.token_total(), a.token_estimate + b.token_estimate)
        self.assertEqual(len(bundle.refs()), 2)
        rendered = bundle.render_context()
        self.assertIn("a", rendered)
        self.assertIn("b", rendered)
        roundtrip = ContextBundle.from_dict(bundle.to_dict())
        self.assertEqual(len(roundtrip.items), 2)

    def test_blocked_item_excluded_from_render(self) -> None:
        self._write(".env", f"SECRET={FAKE_TOKEN}\n")
        blocked = self.resolver.resolve_file(".env")
        clean = self.resolver.resolve_text("visible", display_name="vis")
        bundle = ContextBundle.create((blocked, clean))
        self.assertEqual(len(bundle.blocked_items()), 1)
        rendered = bundle.render_context()
        self.assertIn("visible", rendered)
        self.assertNotIn(FAKE_TOKEN, rendered)

    def test_budgeter_drops_over_budget(self) -> None:
        items = tuple(self.resolver.resolve_text("palabra " * 50, display_name=f"i{n}") for n in range(5))
        budgeter = ContextBudgeter(max_tokens=items[0].token_estimate + 1)
        kept, dropped = budgeter.fit(items)
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(dropped), 4)


class TestStore(ContextItemBaseTest):
    def test_store_roundtrip(self) -> None:
        store = ContextItemStore(self.ctx.profile.data_dir)
        item = self.resolver.resolve_text("hola", display_name="h")
        store.append(item)
        self.assertEqual(len(store.list()), 1)
        self.assertIsNotNone(store.get(item.id))
        self.assertTrue(store.delete(item.id))
        self.assertEqual(len(store.list()), 0)

    def test_store_never_persists_raw_secret(self) -> None:
        store = ContextItemStore(self.ctx.profile.data_dir)
        item = self.resolver.resolve_text(f"token {FAKE_TOKEN}")
        store.append(item)
        on_disk = (self.ctx.profile.data_dir / "context" / "items.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(FAKE_TOKEN, on_disk)

    def test_blob_is_redacted(self) -> None:
        store = ContextItemStore(self.ctx.profile.data_dir)
        ref = store.put_blob("deadbeef", f"linea con {FAKE_TOKEN}")
        self.assertNotIn(FAKE_TOKEN, store.get_blob(ref))

    def test_concurrent_appends_do_not_corrupt(self) -> None:
        # NEXO-AUDIT-011: los appends concurrentes serializan por el lock por-ruta y
        # quedan todos persistidos sin corromper el JSONL (sin lineas entrelazadas).
        import threading

        store = ContextItemStore(self.ctx.profile.data_dir)
        count = 40

        def _worker(n: int) -> None:
            store.append(self.resolver.resolve_text(f"item-{n}", display_name=f"d{n}"))

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(ContextItemStore(self.ctx.profile.data_dir).list()), count)
        on_disk = (self.ctx.profile.data_dir / "context" / "items.jsonl").read_text(encoding="utf-8")
        nonempty = [line for line in on_disk.splitlines() if line.strip()]
        self.assertEqual(len(nonempty), count)
        for line in nonempty:
            json.loads(line)  # cada linea es JSON valido (no hubo escritura entrelazada)


class TestHelpers(ContextItemBaseTest):
    def test_new_context_id_shape(self) -> None:
        cid = new_context_id()
        self.assertTrue(cid.startswith("ctx_"))
        self.assertEqual(len(cid), len("ctx_") + 12)

    def test_redaction_result(self) -> None:
        clean = redact_context_value("nada que ocultar")
        self.assertEqual(clean.findings, 0)
        self.assertFalse(clean.redacted)
        dirty = redact_context_value(f"clave {FAKE_TOKEN}")
        self.assertGreaterEqual(dirty.findings, 1)
        self.assertTrue(dirty.redacted)
        self.assertIn("secret", dirty.categories)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
