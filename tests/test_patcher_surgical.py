"""Ola B: RepoPatcher materializa SEARCH/REPLACE a contenido completo antes del PendingPatch."""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.patcher import PatchOperation, PendingPatch, RepoPatcher, patch_extraction_errors
from nexo.project_context import ProjectContextManager
from nexo.validator import ResponseValidator

MODULE = "\n".join(f"line_{n} = {n}" for n in range(1, 801)) + "\n"

APP = """def greet(name):
    message = "hola " + name
    return message


def farewell(name):
    return "adios " + name
"""


class SurgicalPatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"surgical-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text(APP, encoding="utf-8")
        (self.root / "big.py").write_text(MODULE, encoding="utf-8")
        (self.root / "legacy.py").write_text("print('hola')\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.patcher = RepoPatcher(self.context)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _block(path: str, search: str, replace: str) -> str:
        return f"path={path}\n<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"

    def test_search_replace_is_materialized_to_full_content(self) -> None:
        response = "Cambio minimo:\n\n" + self._block(
            "app.py", '    message = "hola " + name\n    return message\n', '    return "hola " + name\n'
        )

        pending = self.patcher.extract(response)

        assert pending is not None
        self.assertEqual(pending.paths, ("app.py",))
        change = pending.changes[0]
        self.assertEqual(change.operation, PatchOperation.REPLACE)
        self.assertEqual(change.language, "py")
        self.assertEqual(
            change.content,
            'def greet(name):\n    return "hola " + name\n\n\ndef farewell(name):\n    return "adios " + name\n',
        )

    def test_five_line_change_in_800_line_file_keeps_the_rest_untouched(self) -> None:
        search = "line_400 = 400\nline_401 = 401\nline_402 = 402\n"
        replace = "line_400 = 0\nline_401 = 1\nline_402 = 2\nextra_a = 1\nextra_b = 2\n"
        response = self._block("big.py", search, replace)

        pending = self.patcher.extract(response)

        assert pending is not None
        content = pending.changes[0].content
        original = MODULE.splitlines()
        new = content.splitlines()
        self.assertEqual(len(new), 802)
        self.assertEqual(new[:399], original[:399])
        self.assertEqual(new[404:], original[402:])
        # El modelo solo emitio el bloque, no las 800 lineas.
        self.assertLess(len(response), len(MODULE) // 20)

    def test_preview_snapshot_apply_and_restore_work_on_materialized_patch(self) -> None:
        pending = self.patcher.extract(
            self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n')
        )
        assert pending is not None

        preview = self.patcher.preview(pending)
        self.assertIn("```diff", preview)
        self.assertIn('-    return "adios " + name', preview)
        self.assertIn('+    return "chau " + name', preview)

        snapshot = self.patcher.snapshot(pending)
        self.patcher.apply(pending)
        self.assertIn('"chau "', (self.root / "app.py").read_text(encoding="utf-8"))
        self.patcher.restore(snapshot)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), APP)

    def test_workspace_fence_still_rejects_paths_outside_project(self) -> None:
        pending = self.patcher.extract(self._block("../evil.py", "a\n", "b\n"))

        self.assertIsNone(pending)
        errors = patch_extraction_errors(self.patcher, self._block("../evil.py", "a\n", "b\n"))
        self.assertIn("fuera del proyecto", errors[0])

    def test_failure_returns_no_patch_and_rich_errors(self) -> None:
        response = self._block("app.py", "def greet(name):\n    text = 'hello'\n    return text\n", "x\n")

        extraction = self.patcher.extract_detailed(response)

        self.assertIsNone(extraction.pending_patch)
        self.assertEqual(len(extraction.errors), 1)
        self.assertIn("app.py", extraction.errors[0])
        self.assertIn("Lineas reales mas parecidas", extraction.errors[0])
        self.assertIn('message = "hola " + name', extraction.errors[0])

    def test_all_or_nothing_when_one_of_two_blocks_fails(self) -> None:
        good = self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n')
        bad = self._block("legacy.py", "print('no existe')\n", "print('x')\n")

        extraction = self.patcher.extract_detailed(good + "\n" + bad)

        self.assertIsNone(extraction.pending_patch)
        self.assertEqual(len(extraction.errors), 1)
        self.assertIn("legacy.py", extraction.errors[0])

    def test_multiple_files_in_one_response(self) -> None:
        response = (
            self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n')
            + "\n"
            + self._block("legacy.py", "print('hola')\n", "print('hola mundo')\n")
        )

        pending = self.patcher.extract(response)

        assert pending is not None
        self.assertEqual(pending.paths, ("app.py", "legacy.py"))

    def test_new_file_with_empty_search_is_a_create(self) -> None:
        pending = self.patcher.extract("path=pkg/new_mod.py\n<<<<<<< SEARCH\n=======\nx = 1\n>>>>>>> REPLACE\n")

        assert pending is not None
        self.assertEqual(pending.changes[0].operation, PatchOperation.CREATE)
        self.assertEqual(pending.changes[0].content, "x = 1\n")
        self.patcher.apply(pending)
        self.assertEqual((self.root / "pkg" / "new_mod.py").read_text(encoding="utf-8"), "x = 1\n")

    def test_delete_and_rename_operations(self) -> None:
        delete = self.patcher.extract("path=legacy.py\noperation: delete\n<<<<<<< SEARCH\n=======\n>>>>>>> REPLACE\n")
        rename = self.patcher.extract(
            "path=legacy.py\noperation: rename\nnew_path=renamed.py\n<<<<<<< SEARCH\n=======\n>>>>>>> REPLACE\n"
        )

        assert delete is not None and rename is not None
        self.assertEqual(delete.changes[0].operation, PatchOperation.DELETE)
        self.assertEqual(rename.changes[0].operation, PatchOperation.RENAME)
        self.assertEqual(rename.changes[0].new_path, "renamed.py")
        self.patcher.apply(rename)
        self.assertTrue((self.root / "renamed.py").exists())
        self.assertFalse((self.root / "legacy.py").exists())

    def test_approximate_match_is_flagged_in_reason(self) -> None:
        response = self._block(
            "app.py",
            'def greet(name):\n    message = "hola "+name\n    return message\n',
            'def greet(name):\n    return "hola " + name\n',
        )

        pending = self.patcher.extract(response)

        assert pending is not None
        self.assertIn("aproximada", pending.changes[0].reason)

    def test_legacy_markdown_and_json_formats_still_work(self) -> None:
        markdown = self.patcher.extract("```python path=legacy.py\nprint('adios')\n```")
        structured = self.patcher.extract(
            "```json\n"
            + json.dumps({"changes": [{"operation": "replace", "path": "legacy.py", "content": "print('json')\n"}]})
            + "\n```"
        )

        assert markdown is not None and structured is not None
        self.assertEqual(markdown.changes[0].content, "print('adios')\n")
        self.assertEqual(structured.changes[0].content, "print('json')\n")

    def test_markdown_fence_containing_search_replace_is_not_a_full_file(self) -> None:
        fenced = (
            "```python path=app.py\n"
            + self._block("app.py", '    return "adios " + name\n', "    return 1\n")
            + "```\n"
        )

        pending = self.patcher.extract(fenced)

        assert pending is not None
        self.assertNotIn("<<<<<<<", pending.changes[0].content)
        self.assertIn("return 1", pending.changes[0].content)

    def test_mixed_formats_surgical_plus_full_file_for_other_paths(self) -> None:
        response = (
            self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n')
            + "\n```python path=nuevo.py\nprint('nuevo')\n```\n"
        )

        pending = self.patcher.extract(response)

        assert pending is not None
        self.assertEqual(sorted(pending.paths), ["app.py", "nuevo.py"])

    def test_same_path_in_surgical_and_full_file_is_ambiguous(self) -> None:
        response = (
            self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n')
            + "\n```python path=app.py\nprint('completo')\n```\n"
        )

        extraction = self.patcher.extract_detailed(response)

        self.assertIsNone(extraction.pending_patch)
        self.assertIn("app.py", extraction.errors[0])

    def test_duplicate_blocks_for_same_file_apply_sequentially(self) -> None:
        response = self._block("app.py", '    return "adios " + name\n', '    return "chau " + name\n') + self._block(
            "app.py", '    message = "hola " + name\n', '    message = "buenas " + name\n'
        )

        pending = self.patcher.extract(response)

        assert pending is not None
        self.assertEqual(len(pending.changes), 1)
        self.assertIn('"chau "', pending.changes[0].content)
        self.assertIn('"buenas "', pending.changes[0].content)

    def test_json_edits_are_materialized(self) -> None:
        payload = {
            "changes": [
                {
                    "path": "app.py",
                    "edits": [{"search": '    return "adios " + name\n', "replace": '    return "chau " + name\n'}],
                }
            ]
        }

        pending = self.patcher.extract("```json\n" + json.dumps(payload) + "\n```")

        assert pending is not None
        self.assertIn('"chau "', pending.changes[0].content)
        self.assertIn("def greet", pending.changes[0].content)

    def test_json_edits_failures_never_wipe_the_file(self) -> None:
        bad_shape = {"changes": [{"path": "app.py", "edits": [{"search": "x"}]}]}
        both = {"changes": [{"path": "app.py", "content": "x\n", "edits": [{"search": "a", "replace": "b"}]}]}
        no_match = {"changes": [{"path": "app.py", "edits": [{"search": "zzz\nqqq\nwww\n", "replace": "y\n"}]}]}

        for payload in (bad_shape, both, no_match):
            with self.subTest(payload=payload):
                extraction = self.patcher.extract_detailed("```json\n" + json.dumps(payload) + "\n```")
                self.assertIsNone(extraction.pending_patch)
                self.assertTrue(extraction.errors)

    def test_sensitive_path_errors_do_not_echo_file_content(self) -> None:
        (self.root / ".env").write_text("API_TOKEN=supersecretvalue123\nMODE=dev\n", encoding="utf-8")

        extraction = self.patcher.extract_detailed(self._block(".env", "API_TOKEN=otro\nMODE=prod\n", "x\n"))

        self.assertIsNone(extraction.pending_patch)
        self.assertNotIn("supersecretvalue123", extraction.errors[0])
        self.assertIn("ruta sensible", extraction.errors[0])

    def test_errors_redact_secrets_in_snippets(self) -> None:
        (self.root / "settings.py").write_text(
            'API_KEY = "sk-abcdefghijklmnopqrstuvwxyz0123"\nDEBUG = True\nMODE = "dev"\n', encoding="utf-8"
        )

        extraction = self.patcher.extract_detailed(
            self._block("settings.py", 'API_KEY = "otro"\nDEBUG = False\nMODE = "prod"\n', "x\n")
        )

        self.assertIsNone(extraction.pending_patch)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz0123", extraction.errors[0])

    def test_non_utf8_file_is_not_corrupted(self) -> None:
        (self.root / "latin.txt").write_bytes("caf\xe9 uno\ndos\ntres\n".encode("latin-1"))

        extraction = self.patcher.extract_detailed(self._block("latin.txt", "dos\n", "DOS\n"))

        self.assertIsNone(extraction.pending_patch)
        self.assertIn("UTF-8", extraction.errors[0])

    def test_extract_without_surgical_markers_is_unchanged(self) -> None:
        self.assertIsNone(self.patcher.extract("sin codigo aplicable"))
        self.assertEqual(self.patcher.extract_detailed("sin codigo aplicable").errors, ())


class SurgicalValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"surgical-val-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text(APP, encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.patcher = RepoPatcher(self.context)
        inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        inventory.refresh()
        self.validator = ResponseValidator(
            project_context=self.context,
            inventory=inventory,
            patcher=self.patcher,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _validate(self, response: str):
        return self.validator.validate(
            user_input="corrige app.py",
            response=response,
            effective_mode="depuracion",
            route_reason="fix_request",
            retrieval_paths=("app.py",),
        )

    def test_unmatched_search_surfaces_rich_error_as_validation_issue(self) -> None:
        response = (
            "path=app.py\n<<<<<<< SEARCH\ndef greet(name):\n    text = 'hello'\n    return text\n"
            "=======\ny\n>>>>>>> REPLACE\n"
        )

        result = self._validate(response)

        self.assertTrue(result.requires_revision)
        joined = "\n".join(result.issues)
        self.assertIn("Patch no aplicable", joined)
        self.assertIn("Lineas reales mas parecidas", joined)
        self.assertNotIn("faltó un patch aplicable", joined)
        self.assertTrue(any("SEARCH/REPLACE" in item for item in result.guidance))

    def test_applicable_search_replace_passes_the_patch_check(self) -> None:
        response = (
            "Cambio: arreglo la despedida.\n"
            'path=app.py\n<<<<<<< SEARCH\n    return "adios " + name\n=======\n    return "chau " + name\n'
            ">>>>>>> REPLACE\n"
        )

        result = self._validate(response)

        joined = "\n".join(result.issues)
        self.assertNotIn("Patch no aplicable", joined)
        self.assertNotIn("faltó un patch aplicable", joined)


class PendingPatchContractTests(unittest.TestCase):
    def test_pending_patch_roundtrip_stays_full_content(self) -> None:
        # El payload que viaja (bridge/approvals) nunca contiene marcadores SEARCH/REPLACE.
        workspace_root = Path(__file__).resolve().parents[1]
        root = workspace_root / ".test_tmp" / f"surgical-rt-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        (root / ".git").mkdir(parents=True, exist_ok=True)
        (root / "app.py").write_text(APP, encoding="utf-8")
        try:
            patcher = RepoPatcher(ProjectContextManager(root, ".chatbot_data"))
            pending = patcher.extract(
                'path=app.py\n<<<<<<< SEARCH\n    return "adios " + name\n=======\n    return 1\n>>>>>>> REPLACE\n'
            )
            assert pending is not None
            restored = PendingPatch.from_dict(pending.to_dict())
            assert restored is not None
            self.assertEqual(restored.changes[0].content, pending.changes[0].content)
            self.assertNotIn("SEARCH", json.dumps(pending.to_dict()["changes"]))
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
