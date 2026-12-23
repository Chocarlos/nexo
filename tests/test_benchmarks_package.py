from __future__ import annotations

import importlib
import sys
import types
import unittest


class TestBenchmarksPackageImport(unittest.TestCase):
    """Verifica que el paquete benchmarks es importable y tiene la estructura esperada."""

    def test_package_is_importable(self) -> None:
        import benchmarks

        self.assertIsInstance(benchmarks, types.ModuleType)

    def test_package_has_docstring(self) -> None:
        import benchmarks

        self.assertIsNotNone(benchmarks.__doc__)
        self.assertGreater(len(benchmarks.__doc__.strip()), 0)

    def test_package_name_is_benchmarks(self) -> None:
        import benchmarks

        self.assertEqual(benchmarks.__name__, "benchmarks")

    def test_package_in_sys_modules_after_import(self) -> None:
        import benchmarks  # noqa: F401

        self.assertIn("benchmarks", sys.modules)

    def test_package_importable_via_importlib(self) -> None:
        mod = importlib.import_module("benchmarks")
        self.assertIsNotNone(mod)

    def test_package_has_path_attribute(self) -> None:
        import benchmarks

        self.assertTrue(hasattr(benchmarks, "__path__"))

    def test_package_has_file_attribute(self) -> None:
        import benchmarks

        self.assertIsNotNone(benchmarks.__file__)


class TestBenchRagCanonicalizer(unittest.TestCase):
    """Tests unitarios para la función _canonicalize_paths de bench_rag.py."""

    def _get_canonicalizer(self):
        import benchmarks.bench_rag as br

        return br._canonicalize_paths

    def test_module_is_importable(self) -> None:
        import benchmarks.bench_rag as br

        self.assertIsInstance(br, types.ModuleType)

    def test_empty_list_returns_empty(self) -> None:
        fn = self._get_canonicalizer()
        self.assertEqual(fn([]), [])

    def test_backslashes_normalized_to_forward_slashes(self) -> None:
        fn = self._get_canonicalizer()
        result = fn(["chatbot\\agent_loop.py"])
        self.assertIn("chatbot/agent_loop.py", result)

    def test_duplicates_are_removed(self) -> None:
        fn = self._get_canonicalizer()
        paths = ["chatbot/agent_loop.py", "chatbot/agent_loop.py"]
        result = fn(paths)
        self.assertEqual(result.count("chatbot/agent_loop.py"), 1)

    def test_ignored_prefix_filtered_out(self) -> None:
        fn = self._get_canonicalizer()
        paths = ["determined-mcclintock-c9fd8e/some_file.py", "chatbot/agent_loop.py"]
        result = fn(paths)
        self.assertNotIn("determined-mcclintock-c9fd8e/some_file.py", result)
        self.assertIn("chatbot/agent_loop.py", result)

    def test_normal_paths_preserved(self) -> None:
        fn = self._get_canonicalizer()
        paths = ["chatbot/models.py", "chatbot/jobs.py"]
        result = fn(paths)
        self.assertEqual(result, ["chatbot/models.py", "chatbot/jobs.py"])

    def test_order_preserved_for_unique_paths(self) -> None:
        fn = self._get_canonicalizer()
        paths = ["b.py", "a.py", "c.py"]
        result = fn(paths)
        self.assertEqual(result, ["b.py", "a.py", "c.py"])

    def test_mixed_backslash_and_forward_slash(self) -> None:
        fn = self._get_canonicalizer()
        paths = ["chatbot\\learning.py", "chatbot/learning.py"]
        result = fn(paths)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0], "chatbot/learning.py")

    def test_cases_constant_exists(self) -> None:
        import benchmarks.bench_rag as br

        self.assertTrue(hasattr(br, "CASES"))
        self.assertIsInstance(br.CASES, tuple)
        self.assertGreater(len(br.CASES), 0)

    def test_cases_entries_are_tuples_of_two_strings(self) -> None:
        import benchmarks.bench_rag as br

        for entry in br.CASES:
            with self.subTest(entry=entry):
                self.assertIsInstance(entry, tuple)
                self.assertEqual(len(entry), 2)
                self.assertIsInstance(entry[0], str)
                self.assertIsInstance(entry[1], str)

    def test_ignored_prefixes_constant_exists(self) -> None:
        import benchmarks.bench_rag as br

        self.assertTrue(hasattr(br, "IGNORED_PREFIXES"))
        self.assertIsInstance(br.IGNORED_PREFIXES, tuple)

    def test_main_function_exists(self) -> None:
        from benchmarks.bench_rag import main

        self.assertTrue(callable(main))

    def test_semantic_accepted_paths_are_justified_and_keep_primary_target(self) -> None:
        import benchmarks.bench_rag as br

        cases = dict(br.CASES)
        self.assertEqual(set(br.SEMANTIC_ACCEPTED_PATHS), set(cases))
        self.assertEqual(set(br.SEMANTIC_ACCEPTANCE_RATIONALE), set(cases))
        for query, expected_path in br.CASES:
            with self.subTest(query=query):
                accepted = br.SEMANTIC_ACCEPTED_PATHS[query]
                rationale = br.SEMANTIC_ACCEPTANCE_RATIONALE[query]
                self.assertIn(expected_path, accepted)
                self.assertEqual(set(accepted), set(rationale))
                for path, reason in rationale.items():
                    self.assertTrue(path.endswith(".py"), path)
                    self.assertGreaterEqual(len(reason.strip()), 24)

    def test_accepted_paths_falls_back_to_expected_for_unknown_query(self) -> None:
        import benchmarks.bench_rag as br

        self.assertEqual(br._accepted_paths("consulta nueva", "chatbot/foo.py"), ("chatbot/foo.py",))


if __name__ == "__main__":
    unittest.main()
