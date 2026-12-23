from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry, ToolSpec


class ToolSpecContractTests(unittest.TestCase):
    def test_contract_has_all_formal_fields(self) -> None:
        spec = ToolSpec(
            name="apply_patch",
            description="x",
            risk_class="FILE_WRITE",
            side_effects=True,
            timeout_seconds=120,
            redaction_policy="strict",
            allowed_in_modes=("BUILD", "DEBUG"),
            post_execution_validation=True,
            audit_event_type="tool.apply_patch",
        )
        contract = spec.contract()
        for key in (
            "name",
            "risk_class",
            "input_schema",
            "output_schema",
            "side_effects",
            "timeout_seconds",
            "redaction_policy",
            "allowed_in_modes",
            "post_execution_validation",
            "audit_event_type",
            "param_descriptions",
        ):
            self.assertIn(key, contract)
        self.assertTrue(contract["side_effects"])
        self.assertEqual(contract["audit_event_type"], "tool.apply_patch")

    def test_param_descriptions_viaja_en_el_contrato(self) -> None:
        spec = ToolSpec(
            name="read_file",
            description="x",
            risk_class="READ_ONLY",
            input_schema={"path": "string", "start_line": "int?"},
            param_descriptions={"path": "Ruta del archivo.", "start_line": "Primera linea (1-based)."},
        )
        contract = spec.contract()
        self.assertEqual(
            contract["param_descriptions"], {"path": "Ruta del archivo.", "start_line": "Primera linea (1-based)."}
        )

    def test_allowed_in_modes_gating(self) -> None:
        sandboxed = ToolSpec(
            name="run_tests",
            description="x",
            risk_class="SANDBOX",
            allowed_in_modes=("DEBUG", "BUILD", "VALIDATE"),
        )
        self.assertTrue(sandboxed.allowed_in("DEBUG"))
        self.assertFalse(sandboxed.allowed_in("CHAT"))
        anywhere = ToolSpec(name="read_file", description="x", risk_class="READ_ONLY")
        self.assertTrue(anywhere.allowed_in("CHAT"))

    def test_default_audit_event_type_falls_back_to_name(self) -> None:
        spec = ToolSpec(name="search_repo", description="x", risk_class="READ_ONLY")
        self.assertEqual(spec.contract()["audit_event_type"], "tool.search_repo")


class RegistryContractTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"toolc-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "sample.py").write_text("x = 1\n", encoding="utf-8")
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=2000,
        )
        self.inventory.refresh()
        self.patcher = RepoPatcher(self.project_context)
        self.shell = SafeShellRunner(self.root, timeout_seconds=10)
        self.registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=self.shell,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_every_tool_has_a_complete_contract(self) -> None:
        contracts = self.registry.contracts()
        self.assertGreater(len(contracts), 10)
        for contract in contracts:
            self.assertTrue(contract["name"])
            self.assertTrue(contract["risk_class"])
            self.assertIn("side_effects", contract)
            self.assertIn("allowed_in_modes", contract)
            self.assertTrue(contract["audit_event_type"])

    def test_apply_patch_is_side_effecting_and_gated(self) -> None:
        spec = self.registry.get("apply_patch")
        self.assertTrue(spec.side_effects)
        self.assertTrue(spec.requires_approval)
        self.assertFalse(spec.auto_allowed)
        self.assertTrue(spec.post_execution_validation)
        self.assertFalse(spec.allowed_in("CHAT"))

    def test_read_tools_have_no_side_effects(self) -> None:
        for name in ("read_file", "list_dir", "search_repo", "preview_patch"):
            self.assertFalse(self.registry.get(name).side_effects, name)


if __name__ == "__main__":
    unittest.main()
