from __future__ import annotations

import unittest

import nexo.agent_runtime as facade
from nexo import runtime


class RuntimeModuleExtractionTests(unittest.TestCase):
    def test_agent_runtime_keeps_legacy_facade_exports(self) -> None:
        self.assertIs(facade.JobStore, runtime.JobStore)
        self.assertIs(facade.RuntimeScheduler, runtime.RuntimeScheduler)
        self.assertIs(facade.ApprovalGate, runtime.ApprovalGate)
        self.assertIs(facade.JobExecutor, runtime.JobExecutor)
        self.assertIs(facade.RuntimeSnapshot, runtime.RuntimeSnapshot)

    def test_runtime_package_does_not_export_removed_private_strict_path_helper(self) -> None:
        self.assertFalse(hasattr(runtime, "_strict_paths_for_action"))


if __name__ == "__main__":
    unittest.main()
