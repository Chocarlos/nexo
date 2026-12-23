from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.path_resolver import PathResolver
from nexo.project_context import ProjectContextManager
from nexo.router import RouteDecision


class PathResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"path-resolver-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.storage import load_storage\n\ndef route():\n    return load_storage()\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "storage.py").write_text(
            "def load_storage():\n    return {}\n",
            encoding="utf-8",
        )
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_router.py").write_text(
            "from nexo.router import route\n\ndef test_route():\n    assert route() == {}\n",
            encoding="utf-8",
        )
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.resolver = PathResolver(inventory=self.inventory, project_context=self.context)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_extract_target_paths_resolves_fix_request_module_hint(self) -> None:
        route = RouteDecision(
            mode_override="depuracion",
            model_alias="local_default",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )

        paths = self.resolver.extract_target_paths(route, "arregla el modulo router")

        self.assertIn("nexo/router.py", paths)

    def test_resolve_inventory_paths_respects_exclude_and_score_order(self) -> None:
        paths = self.resolver.resolve_inventory_paths(
            "router storage",
            limit=3,
            exclude={"nexo/router.py"},
        )

        self.assertNotIn("nexo/router.py", paths)
        self.assertIn("nexo/storage.py", paths)

    def test_infer_output_path_uses_project_preferred_extension(self) -> None:
        inferred = self.resolver.infer_output_path("crea un modulo nexo/cache_local")

        self.assertEqual(inferred, "nexo/cache_local.py")


if __name__ == "__main__":
    unittest.main()
