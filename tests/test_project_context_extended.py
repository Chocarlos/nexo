from __future__ import annotations

import tempfile
import unittest
import warnings
from pathlib import Path

from nexo.project_context import (
    ProjectContextManager,
    _load_gitignore_patterns,
    _load_gitignore_spec,
    _matches_gitignore_patterns,
)


def _make_ctx(tmp: Path) -> ProjectContextManager:
    return ProjectContextManager(tmp, ".chatbot_data")


class TempPathTestCase(unittest.TestCase):
    def make_tmp_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class TestReadTextFile(TempPathTestCase):
    def test_reads_python_file(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "module.py"
        target.write_text("def hello(): pass\n", encoding="utf-8")
        ctx = _make_ctx(tmp)
        path, content = ctx.read_text_file("module.py", max_chars=10000)
        self.assertEqual(content, "def hello(): pass\n")

    def test_truncates_large_file(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "big.py"
        target.write_text("x" * 200, encoding="utf-8")
        ctx = _make_ctx(tmp)
        _, content = ctx.read_text_file("big.py", max_chars=10)
        self.assertIn("truncado", content)

    def test_unsupported_extension_raises(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "binary.exe"
        target.write_bytes(b"\x00\x01\x02\x03")
        ctx = _make_ctx(tmp)
        with self.assertRaises(ValueError):
            ctx.read_text_file("binary.exe", max_chars=1000)

    def test_missing_file_raises(self) -> None:
        tmp = self.make_tmp_path()
        ctx = _make_ctx(tmp)
        with self.assertRaises(FileNotFoundError):
            ctx.read_text_file("nonexistent.py", max_chars=1000)

    def test_important_file_reads_even_without_extension(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "README.md"
        target.write_text("# README\nProject docs", encoding="utf-8")
        ctx = _make_ctx(tmp)
        path, content = ctx.read_text_file("README.md", max_chars=10000)
        self.assertIn("README", content)

    def test_redacts_env_file_after_canonical_resolution(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / ".env.production"
        target.write_text("OPENAI_API_KEY=sk-abcdefghijklmnop123456\nSAFE=value\n", encoding="utf-8")
        ctx = _make_ctx(tmp)

        path, content = ctx.read_text_file("nested/../.env.production", max_chars=10000)

        self.assertEqual(path, target.resolve())
        self.assertIn("OPENAI_API_KEY=[REDACTED]", content)
        self.assertNotIn("sk-abcdefghijklmnop123456", content)
        self.assertIn("SAFE=value", content)

    def test_redacts_sensitive_path_marked_by_risk_policy(self) -> None:
        tmp = self.make_tmp_path()
        config_dir = tmp / "config"
        config_dir.mkdir()
        target = config_dir / "credentials.json"
        target.write_text('{"token": "sk-abcdefghijklmnop123456"}', encoding="utf-8")
        ctx = _make_ctx(tmp)

        _, content = ctx.read_text_file("config/credentials.json", max_chars=10000)

        self.assertEqual(content, '{"token": "[REDACTED_API_KEY]"}')

    def test_redacts_secret_in_otherwise_normal_text_file(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "module.py"
        target.write_text("OPENAI_API_KEY=sk-abcdefghijklmnop123456\nprint('ok')\n", encoding="utf-8")
        ctx = _make_ctx(tmp)

        _, content = ctx.read_text_file("module.py", max_chars=10000)

        self.assertIn("OPENAI_API_KEY=[REDACTED]", content)
        self.assertNotIn("sk-abcdefghijklmnop123456", content)

    def test_redacts_secret_under_sensitive_directory_component(self) -> None:
        tmp = self.make_tmp_path()
        secrets_dir = tmp / "secrets"
        secrets_dir.mkdir()
        target = secrets_dir / "config.txt"
        target.write_text("token=sk-abcdefghijklmnop123456\n", encoding="utf-8")
        ctx = _make_ctx(tmp)

        path, content = ctx.read_text_file("nested/../secrets/config.txt", max_chars=10000)

        self.assertEqual(path, target.resolve())
        self.assertIn("token=[REDACTED]", content)
        self.assertNotIn("sk-abcdefghijklmnop123456", content)

    def test_non_sensitive_file_content_is_unchanged(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "module.py"
        target.write_text("config_value=plain-secret-value\n", encoding="utf-8")
        ctx = _make_ctx(tmp)

        _, content = ctx.read_text_file("module.py", max_chars=10000)

        self.assertEqual(content, "config_value=plain-secret-value\n")


class TestListEntries(TempPathTestCase):
    def test_lists_directory_contents(self) -> None:
        tmp = self.make_tmp_path()
        (tmp / "file_a.py").write_text("a", encoding="utf-8")
        (tmp / "file_b.py").write_text("b", encoding="utf-8")
        (tmp / "subdir").mkdir()
        ctx = _make_ctx(tmp)
        base, entries = ctx.list_entries(None)
        self.assertGreater(len(entries), 0)

    def test_lists_file_directly(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "module.py"
        target.write_text("x", encoding="utf-8")
        ctx = _make_ctx(tmp)
        base, entries = ctx.list_entries("module.py")
        self.assertEqual(entries, ["module.py"])

    def test_raises_for_nonexistent_path(self) -> None:
        tmp = self.make_tmp_path()
        ctx = _make_ctx(tmp)
        with self.assertRaises(FileNotFoundError):
            ctx.list_entries("nonexistent_dir")

    def test_excludes_ignored_dirs(self) -> None:
        tmp = self.make_tmp_path()
        ignored = tmp / "__pycache__"
        ignored.mkdir()
        (ignored / "module.pyc").write_text("x", encoding="utf-8")
        ctx = _make_ctx(tmp)
        _, entries = ctx.list_entries(None)
        self.assertFalse(any("__pycache__" in e for e in entries))


class TestTailTextFile(TempPathTestCase):
    def test_returns_last_n_lines(self) -> None:
        tmp = self.make_tmp_path()
        lines = [f"line {i}" for i in range(100)]
        target = tmp / "log.txt"
        target.write_text("\n".join(lines), encoding="utf-8")
        ctx = _make_ctx(tmp)
        _, content = ctx.tail_text_file("log.txt", lines=10, max_chars=10000)
        result_lines = content.splitlines()
        self.assertLessEqual(len(result_lines), 10)
        self.assertIn("line 99", content)

    def test_truncates_very_long_tail(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "huge.txt"
        target.write_text("x\n" * 200, encoding="utf-8")
        ctx = _make_ctx(tmp)
        _, content = ctx.tail_text_file("huge.txt", lines=100, max_chars=5)
        self.assertIn("truncado", content)


class TestIterProjectPaths(TempPathTestCase):
    def test_finds_python_files(self) -> None:
        tmp = self.make_tmp_path()
        (tmp / "module.py").write_text("x", encoding="utf-8")
        subdir = tmp / "chatbot"
        subdir.mkdir()
        (subdir / "core.py").write_text("y", encoding="utf-8")
        ctx = _make_ctx(tmp)
        paths = ctx.iter_project_paths()
        path_names = [p.name for p in paths]
        self.assertIn("module.py", path_names)
        self.assertIn("core.py", path_names)

    def test_excludes_ignored_dirs(self) -> None:
        tmp = self.make_tmp_path()
        pycache = tmp / "__pycache__"
        pycache.mkdir()
        (pycache / "cached.pyc").write_text("x", encoding="utf-8")
        ctx = _make_ctx(tmp)
        paths = ctx.iter_project_paths()
        self.assertFalse(any("__pycache__" in str(p) for p in paths))

    def test_respects_max_scan_depth(self) -> None:
        tmp = self.make_tmp_path()
        # Create nested directories beyond default depth
        deep = tmp
        for i in range(12):
            deep = deep / f"level{i}"
            deep.mkdir()
        (deep / "deep_file.py").write_text("x", encoding="utf-8")
        ctx = ProjectContextManager(tmp, ".chatbot_data", max_scan_depth=3)
        paths = ctx.iter_project_paths()
        self.assertFalse(any("deep_file.py" in str(p) for p in paths))


class TestBuildProjectOverview(TempPathTestCase):
    def test_returns_string_with_project_name(self) -> None:
        tmp = self.make_tmp_path()
        ctx = _make_ctx(tmp)
        overview = ctx.build_project_overview()
        self.assertIsInstance(overview, str)
        self.assertIn(tmp.name, overview)

    def test_includes_important_files_when_present(self) -> None:
        tmp = self.make_tmp_path()
        (tmp / "README.md").write_text("# Docs", encoding="utf-8")
        ctx = _make_ctx(tmp)
        overview = ctx.build_project_overview()
        self.assertIn("README.md", overview)

    def test_includes_extension_counts(self) -> None:
        tmp = self.make_tmp_path()
        for i in range(3):
            (tmp / f"module{i}.py").write_text("x", encoding="utf-8")
        ctx = _make_ctx(tmp)
        overview = ctx.build_project_overview()
        self.assertIn(".py", overview)


class TestIsIgnoredPath(TempPathTestCase):
    def test_ignored_dir_name_in_path(self) -> None:
        tmp = self.make_tmp_path()
        ctx = _make_ctx(tmp)
        candidate = tmp / "__pycache__" / "module.pyc"
        result = ctx._is_ignored_path(candidate, gitignore_spec=None, gitignore_patterns=[])
        self.assertTrue(result)

    def test_non_ignored_path_returns_false(self) -> None:
        tmp = self.make_tmp_path().resolve()
        ctx = _make_ctx(tmp)
        candidate = tmp / "chatbot" / "core.py"
        result = ctx._is_ignored_path(candidate, gitignore_spec=None, gitignore_patterns=[])
        self.assertFalse(result)

    def test_path_outside_root_returns_true(self) -> None:
        tmp = self.make_tmp_path()
        ctx = _make_ctx(tmp)
        outside = self.make_tmp_path() / "outside.py"
        result = ctx._is_ignored_path(outside, gitignore_spec=None, gitignore_patterns=[])
        self.assertTrue(result)


class TestLoadGitignorePatterns(TempPathTestCase):
    def test_missing_gitignore_returns_empty(self) -> None:
        tmp = self.make_tmp_path()
        result = _load_gitignore_patterns(tmp)
        self.assertEqual(result, [])

    def test_parses_patterns(self) -> None:
        tmp = self.make_tmp_path()
        (tmp / ".gitignore").write_text("*.pyc\n# comment\n__pycache__/\n", encoding="utf-8")
        result = _load_gitignore_patterns(tmp)
        self.assertIn("*.pyc", result)
        self.assertIn("__pycache__/", result)
        self.assertNotIn("# comment", result)

    def test_pathspec_loader_uses_non_deprecated_gitwildmatch(self) -> None:
        tmp = self.make_tmp_path()
        (tmp / ".gitignore").write_text("node_modules/\n*.log\n", encoding="utf-8")

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            spec = _load_gitignore_spec(tmp)

        self.assertIsNotNone(spec)
        self.assertTrue(spec.match_file("node_modules/pkg/index.js"))
        self.assertTrue(spec.match_file("debug.log"))
        deprecations = [
            item for item in caught if issubclass(item.category, (DeprecationWarning, PendingDeprecationWarning))
        ]
        self.assertEqual(
            deprecations,
            [],
            f"pathspec emitio warnings de deprecacion inesperados: {[str(w.message) for w in deprecations]}",
        )


class TestMatchesGitignorePatterns(unittest.TestCase):
    def test_empty_patterns_returns_false(self) -> None:
        result = _matches_gitignore_patterns("chatbot/core.py", [], is_dir=False)
        self.assertFalse(result)

    def test_wildcard_matches_file(self) -> None:
        result = _matches_gitignore_patterns("chatbot/module.pyc", ["*.pyc"], is_dir=False)
        self.assertTrue(result)

    def test_directory_only_pattern_does_not_match_file(self) -> None:
        result = _matches_gitignore_patterns("__pycache__", ["__pycache__/"], is_dir=False)
        self.assertFalse(result)

    def test_directory_only_pattern_matches_dir(self) -> None:
        result = _matches_gitignore_patterns("__pycache__", ["__pycache__/"], is_dir=True)
        self.assertTrue(result)

    def test_anchored_pattern_matches_root_only(self) -> None:
        result = _matches_gitignore_patterns("dist", ["/dist"], is_dir=False)
        self.assertTrue(result)

    def test_negation_pattern_skipped(self) -> None:
        result = _matches_gitignore_patterns("chatbot/core.py", ["!chatbot/core.py"], is_dir=False)
        self.assertFalse(result)

    def test_empty_path_returns_false(self) -> None:
        result = _matches_gitignore_patterns("", ["*.py"], is_dir=False)
        self.assertFalse(result)

    def test_bare_name_matches_nested_dir(self) -> None:
        result = _matches_gitignore_patterns("chatbot/__pycache__", ["__pycache__"], is_dir=True)
        self.assertTrue(result)


class TestDiscoverRoot(TempPathTestCase):
    def test_discovers_git_root(self) -> None:
        tmp = self.make_tmp_path().resolve()
        (tmp / ".git").mkdir()
        (tmp / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        subdir = tmp / "chatbot"
        subdir.mkdir()
        ctx = ProjectContextManager(subdir, ".chatbot_data")
        self.assertEqual(ctx.root_path, tmp)

    def test_fallback_to_workspace_when_no_git(self) -> None:
        tmp = self.make_tmp_path().resolve()
        ctx = ProjectContextManager(tmp, ".chatbot_data")
        self.assertEqual(ctx.root_path, tmp)


class TestResolveOpenTarget(TempPathTestCase):
    def test_resolves_to_path(self) -> None:
        tmp = self.make_tmp_path()
        target = tmp / "module.py"
        target.write_text("x", encoding="utf-8")
        ctx = _make_ctx(tmp)
        result = ctx.resolve_open_target("module.py")
        self.assertEqual(result, target.resolve())


if __name__ == "__main__":
    unittest.main()
