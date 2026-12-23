"""NX-04 / GAP-NEXO-008: cierre end-to-end del flujo approval_required de MCP.

El server MCP (proceso A) crea la request con respaldo en archivo; el host
(proceso B, REPL /mcp) la aprueba sobre el mismo directorio; el reintento en A
la consume UNA sola vez con digest-binding y TTL.
"""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from nexo.commands.mcp_commands import handle_mcp_command
from nexo.mcp_approval_broker import McpApprovalBroker
from tests.test_builtin_commands import _make_context


class CrossProcessBrokerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.approvals_dir = Path(self._tmp.name) / "mcp_approvals"

    def _server_broker(self, **kwargs) -> McpApprovalBroker:
        return McpApprovalBroker(approvals_dir=self.approvals_dir, **kwargs)

    def _host_broker(self) -> McpApprovalBroker:
        # Proceso distinto simulado: instancia nueva sin estado en memoria.
        return McpApprovalBroker(approvals_dir=self.approvals_dir)

    def test_host_approval_closes_flow_end_to_end(self) -> None:
        server = self._server_broker()
        request = server.create("apply_patch", {"path": "a.py"}, "FILE_WRITE", "confirm")
        # Sin aprobacion, el reintento no pasa.
        self.assertFalse(server.consume(request.approval_id, "apply_patch", {"path": "a.py"}))
        # El host (otro proceso) lista y aprueba.
        host = self._host_broker()
        pending = host.pending()
        self.assertEqual([item["approval_id"] for item in pending], [request.approval_id])
        self.assertTrue(host.approve(request.approval_id))
        # El server consume una sola vez, con digest exacto.
        self.assertFalse(server.consume(request.approval_id, "apply_patch", {"path": "OTRO.py"}))
        self.assertTrue(server.consume(request.approval_id, "apply_patch", {"path": "a.py"}))
        self.assertFalse(server.consume(request.approval_id, "apply_patch", {"path": "a.py"}))

    def test_single_use_across_processes(self) -> None:
        server = self._server_broker()
        request = server.create("write_file", {"p": 1}, "FILE_WRITE", "confirm")
        self.assertTrue(self._host_broker().approve(request.approval_id))
        other = self._host_broker()
        self.assertTrue(other.consume(request.approval_id, "write_file", {"p": 1}))
        # El segundo proceso ya no puede reclamar el archivo.
        self.assertFalse(server.consume(request.approval_id, "write_file", {"p": 1}))

    def test_strict_approval_cannot_be_replaced_by_confirm_or_legacy_flag(self) -> None:
        server = self._server_broker()
        ordinary = server.create("write_file", {"p": 1}, "FILE_WRITE", "confirm")
        self.assertTrue(server.approve(ordinary.approval_id))
        self.assertFalse(server.consume(ordinary.approval_id, "write_file", {"p": 1}, require_strict=True))
        strict = server.create("write_file", {"p": 1}, "FILE_WRITE", "confirm_strict")
        state = self.approvals_dir / f"{strict.approval_id}.json"
        payload = json.loads(state.read_text(encoding="utf-8"))
        payload["approved"] = True
        payload.pop("strict_confirmed")
        state.write_text(json.dumps(payload), encoding="utf-8")
        host = self._host_broker()
        self.assertFalse(host.consume(strict.approval_id, "write_file", {"p": 1}, require_strict=True))
        self.assertFalse(host.approve(strict.approval_id))
        self.assertTrue(host.approve(strict.approval_id, confirmation_token=strict.confirmation_token))

        def consume(_index: int) -> bool:
            restarted = self._host_broker()
            return restarted.consume(strict.approval_id, "write_file", {"p": 1}, require_strict=True)

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(consume, range(2))), 1)
        self.assertFalse(host.approve(strict.approval_id, confirmation_token=strict.confirmation_token))

    def test_expired_request_cannot_be_approved_nor_consumed(self) -> None:
        server = self._server_broker(ttl_seconds=-1.0)
        request = server.create("write_file", {}, "FILE_WRITE", "confirm")
        host = self._host_broker()
        self.assertFalse(host.approve(request.approval_id))
        self.assertFalse(server.consume(request.approval_id, "write_file", {}))

    def test_deny_removes_backing_file(self) -> None:
        server = self._server_broker()
        request = server.create("write_file", {}, "FILE_WRITE", "confirm")
        self.assertTrue(self._host_broker().deny(request.approval_id))
        self.assertFalse(self._host_broker().approve(request.approval_id))

    def test_no_raw_args_persisted(self) -> None:
        server = self._server_broker()
        secret = "ghp_abc123ABC456def789GHI012jkl345MNO6"
        request = server.create("write_file", {"token": secret}, "FILE_WRITE", "confirm")
        raw = (self.approvals_dir / f"{request.approval_id}.json").read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)

    def test_traversal_like_id_is_rejected(self) -> None:
        host = self._host_broker()
        self.assertFalse(host.approve("../../evil"))
        self.assertFalse(host.deny("..\\evil"))


class McpCommandSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.context = _make_context(
            project_context=SimpleNamespace(profile=SimpleNamespace(data_dir=self.data_dir)), tool_registry=None
        )
        self.server = McpApprovalBroker(approvals_dir=self.data_dir / "mcp_approvals")

    def test_list_approve_and_consume(self) -> None:
        request = self.server.create("apply_patch", {"x": 1}, "FILE_WRITE", "confirm")
        listing = handle_mcp_command("/mcp approvals", self.context)
        self.assertIn(request.approval_id, listing.user_message or "")
        approved = handle_mcp_command(f"/mcp approve {request.approval_id}", self.context)
        self.assertIn("aprobada", (approved.user_message or "").lower())
        self.assertTrue(self.server.consume(request.approval_id, "apply_patch", {"x": 1}))

    def test_deny_from_cli(self) -> None:
        request = self.server.create("apply_patch", {}, "FILE_WRITE", "confirm")
        denied = handle_mcp_command(f"/mcp deny {request.approval_id}", self.context)
        self.assertIn("denegada", (denied.user_message or "").lower())
        self.assertFalse(self.server.consume(request.approval_id, "apply_patch", {}))

    def test_unknown_id_reports_clearly(self) -> None:
        result = handle_mcp_command("/mcp approve mcpappr_000000000000", self.context)
        self.assertIn("No se pudo aprobar", result.user_message or "")

    def test_help_without_profile(self) -> None:
        result = handle_mcp_command("/mcp approvals", _make_context(project_context=None, tool_registry=None))
        self.assertIn("perfil de proyecto", result.user_message or "")


class BrokerHardeningTests(unittest.TestCase):
    """NX-04 residual: atomicidad + permisos + purga + cap del respaldo en disco."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.approvals_dir = Path(self._tmp.name) / "mcp_approvals"

    def _broker(self, **kwargs) -> McpApprovalBroker:
        return McpApprovalBroker(approvals_dir=self.approvals_dir, **kwargs)

    def test_backing_file_is_atomic_and_private(self) -> None:
        import json
        import os
        import stat

        broker = self._broker()
        request = broker.create("apply_patch", {"path": "a.py"}, "FILE_WRITE", "confirm")
        path = self.approvals_dir / f"{request.approval_id}.json"
        # Atomico + JSON valido en toda plataforma (sin .tmp huerfano).
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["approval_id"], request.approval_id)
        self.assertEqual(list(self.approvals_dir.glob("*.tmp")), [])
        # Permisos owner-only comprobables solo en POSIX (Windows usa ACLs).
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.approvals_dir.stat().st_mode), 0o700)

    def test_purge_expired_removes_backing_files(self) -> None:
        broker = self._broker(ttl_seconds=-1.0)  # nace expirada
        request = broker.create("write_file", {}, "FILE_WRITE", "confirm")
        path = self.approvals_dir / f"{request.approval_id}.json"
        self.assertTrue(path.exists())
        removed = broker.purge_expired()
        self.assertEqual(removed, 1)
        self.assertFalse(path.exists())
        self.assertEqual(broker.pending(), [])

    def test_purge_keeps_live_approval(self) -> None:
        broker = self._broker(ttl_seconds=300.0)
        request = broker.create("write_file", {}, "FILE_WRITE", "confirm")
        self.assertEqual(broker.purge_expired(), 0)
        self.assertTrue((self.approvals_dir / f"{request.approval_id}.json").exists())

    def test_pending_cap_fails_closed(self) -> None:
        from nexo.mcp_approval_broker import MAX_PENDING_APPROVALS, McpApprovalBrokerError

        broker = self._broker(ttl_seconds=300.0)
        for i in range(MAX_PENDING_APPROVALS):
            broker.create("write_file", {"i": i}, "FILE_WRITE", "confirm")
        with self.assertRaises(McpApprovalBrokerError):
            broker.create("write_file", {"i": "overflow"}, "FILE_WRITE", "confirm")
        # No dejo un archivo extra por el intento rechazado.
        self.assertEqual(len(list(self.approvals_dir.glob("mcpappr_*.json"))), MAX_PENDING_APPROVALS)


if __name__ == "__main__":
    unittest.main()
