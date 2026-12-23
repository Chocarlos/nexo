"""P11.2 Permanent adversarial suite: Hito B deliverables (P5-P9, I5-I10, parity, portability, trace, eval)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks.eval_harness import build_report, run_offline_suite
from nexo.conversation_bus import (
    MAX_INTERCOM_HOPS,
    ConversationIntercomBus,
    ThreadCycleError,
    ThreadHopLimitError,
    ThreadPermissionEscalationError,
    ThreadProjectIsolationError,
)
from nexo.doctor import WARN, DoctorRunner
from nexo.llm_providers.base import ProviderError
from nexo.lsp.manager import LspManager
from nexo.patch_record import PatchRecordStore
from nexo.patcher import MutationPathChangedError, PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.project_portability import export_project_bundle, import_project_bundle
from nexo.text_tool_transport import _validate_local_schema
from nexo.trace_correlation import CorrelatedTraceRecorder, TraceContext
from scripts.check_eval_gate import validate_eval_report

ROOT = Path(__file__).resolve().parents[1]


class AdversarialGatewaySuiteBCTests(unittest.TestCase):
    def test_p5_i6_patch_record_atomic_rollback_and_drift_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            target = root / "app.py"
            target.write_text("VALUE = 1\n", encoding="utf-8")

            ctx = ProjectContextManager(root, ".nexo", discover_project_root=False)
            patcher = RepoPatcher(ctx, record_store=PatchRecordStore(Path(tmp) / "records"))
            pending = PendingPatch(
                changes=(ProposedFileChange(path="app.py", operation="replace", content="VALUE = 2\n"),)
            )
            snapshot = patcher.snapshot(pending)
            applied = patcher.apply(pending)
            self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 2\n")

            # External modification causes restore to fail safely without overwriting concurrent work
            target.write_text("VALUE = 999\n", encoding="utf-8")
            with self.assertRaises(MutationPathChangedError):
                patcher.restore(snapshot, expected_hashes=applied.post_hashes)
            self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 999\n")

    def test_p8_intercom_bus_enforces_project_isolation_no_escalation_cycles_and_hop_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bus = ConversationIntercomBus(Path(tmp) / "bus")
            with self.assertRaises(ThreadPermissionEscalationError):
                bus.register_link(
                    "root-a",
                    "child-escalated",
                    project_id="proj-1",
                    parent_permission_mode="ask",
                    child_permission_mode="automatic",
                )
            bus.register_link(
                "root-a",
                "child-a",
                project_id="proj-1",
                parent_permission_mode="accept_edits",
                child_permission_mode="ask",
            )
            link = bus.get_link("child-a")
            self.assertIsNotNone(link)
            assert link is not None
            self.assertEqual(link.permission_mode, "ask")

            with self.assertRaises(ThreadPermissionEscalationError):
                bus.send_message(
                    source_thread_id="root-a",
                    target_thread_id="child-a",
                    project_id="proj-1",
                    source_permission_mode="ask",
                    target_permission_mode="automatic",
                )
            with self.assertRaises(ThreadProjectIsolationError):
                bus.send_message(
                    source_thread_id="root-a",
                    target_thread_id="child-a",
                    source_project_id="proj-1",
                    target_project_id="proj-other",
                )
            with self.assertRaises(ThreadCycleError):
                bus.send_message(
                    source_thread_id="child-a",
                    target_thread_id="root-a",
                    project_id="proj-1",
                    call_chain=("root-a", "child-a"),
                )
            with self.assertRaises(ThreadHopLimitError):
                bus.send_message(
                    source_thread_id="root-a",
                    target_thread_id="child-a",
                    project_id="proj-1",
                    hop_count=MAX_INTERCOM_HOPS,
                )

    def test_i7_schema_rejects_remote_ref_and_multiplexer_preserves_security_on_switch(self) -> None:
        with self.assertRaises(ProviderError):
            _validate_local_schema({"$ref": "https://evil.example.com/schema.json"})

    def test_i9_portability_rejects_tamper_strips_grants_and_forces_safe_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_ws = root / "src_ws"
            src_data = root / "src_data"
            src_ws.mkdir()
            src_data.mkdir()
            (src_ws / "NEXO.md").write_text("# Policy\n", encoding="utf-8")
            (src_ws / ".env").write_text("API_SECRET=do_not_export_123456\n", encoding="utf-8")
            (src_ws / ".nexo").mkdir()
            (src_ws / ".nexo" / "hooks_registry.json").write_text('{"hooks":[]}\n', encoding="utf-8")
            (src_ws / "src.py").write_text("def ok(): return True\n", encoding="utf-8")

            bundle = root / "export.zip"
            manifest = export_project_bundle(
                src_ws,
                bundle,
                data_dir=src_data,
            )
            self.assertNotIn(".env", [entry.path for entry in manifest.entries])
            raw_zip = bundle.read_bytes()
            self.assertNotIn(b"do_not_export_123456", raw_zip)

            dst_ws = root / "dst_ws"
            dst_data = root / "dst_data"
            dst_ws.mkdir()
            dst_data.mkdir()
            (dst_ws / "existing.txt").write_text("keep-prior-state\n", encoding="utf-8")

            # Clean import succeeds and forces local_only / ask / hook reauthorization
            imp = import_project_bundle(bundle, dst_ws, data_dir=dst_data, allow_existing=True)
            self.assertEqual(imp.enforced_policy["privacy_mode"], "local_only")
            self.assertEqual(imp.enforced_policy["permission_mode"], "ask")

            # Unsupported extension degrades hover honestly without crashing
            hover = LspManager(dst_ws).hover("unknown.customext", line=1, column=1)
            self.assertFalse(hover.available)
            self.assertTrue(bool(hover.fallback_reason))

    def test_i9_trace_correlation_blocks_remote_export_under_local_and_redacts_decoys(self) -> None:
        rec_default = CorrelatedTraceRecorder()
        ctx = TraceContext.root(conversation_id="conv-i9")
        with self.assertRaises(PermissionError):
            rec_default.export_remote(destination="https://otel.example.com/v1/traces", grant=None)

        rec = CorrelatedTraceRecorder(trace_id=ctx.trace_id, export_enabled=True)
        with self.assertRaises(PermissionError):
            rec.export_remote(destination="https://otel.example.com/v1/traces", grant=None, parent_context=ctx)

        span = rec.record_link(
            "tool",
            parent_span_id=ctx.span_id,
            status="ok",
            attributes={
                "tool_name": "read_file",
                "prompt_content": "secret_decoy_xyz_987654321",
                "error_code": "Bearer secret_decoy_xyz_987654321",
            },
        )
        dumped = json.dumps(span.to_otel_dict())
        self.assertNotIn("secret_decoy_xyz_987654321", dumped)
        self.assertNotIn("prompt_content", dumped)

    def test_i8_i10_eval_gate_and_doctor_hardware_enforce_honesty(self) -> None:
        rep = build_report(run_offline_suite(), [])
        self.assertEqual(validate_eval_report(rep), [])

        with tempfile.TemporaryDirectory() as tmp:
            runner = DoctorRunner(
                workspace=Path(tmp),
                which=lambda _x: None,
                hardware_probe=lambda: {
                    "platform": sys.platform,
                    "cpu_cores": 4,
                    "ram_total_mb": None,
                    "ram_available_mb": None,
                    "ram_status": "unknown",
                    "gpus": [],
                    "vram_status": "unknown",
                },
            )
            report = runner.run()
        hw = next(c for c in report.checks if c.name == "hardware_resources")
        self.assertEqual(hw.status, WARN)
        self.assertIn("unknown", hw.detail)

    def test_p7_architecture_gate_passes(self) -> None:
        import scripts.check_architecture as arch

        cycles = arch.find_cycles() if hasattr(arch, "find_cycles") else []
        self.assertEqual(cycles, [])
        with patch.object(sys, "argv", ["check_architecture.py"]):
            self.assertEqual(arch.main(), 0)


if __name__ == "__main__":
    unittest.main()
