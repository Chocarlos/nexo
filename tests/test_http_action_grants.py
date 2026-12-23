from __future__ import annotations

import unittest
from types import SimpleNamespace

from nexo.http_handlers.http_action_grants import (
    HttpActionGrantStore,
    http_action_digest,
)
from nexo.http_handlers.tool_payloads import _resolve_tool_strict_grant, _tool_action_grant_digest


class HttpActionGrantStoreTests(unittest.TestCase):
    def _digest(self, *argv: str) -> str:
        return http_action_digest(action_kind="git_worktree", argv=list(argv))

    def test_issue_returns_unguessable_grant_and_redeems_once(self) -> None:
        store = HttpActionGrantStore()
        digest = self._digest("git", "worktree", "remove", "feature-x")

        issued = store.issue(action_kind="git_worktree", action_digest=digest)
        grant_id = str(issued["grant_id"])

        self.assertTrue(grant_id.startswith("hgrant_"))
        self.assertGreater(len(grant_id), 24)  # token_urlsafe(24) -> ~32 chars
        ok, reason = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest)
        self.assertTrue(ok)
        self.assertEqual(reason, "")
        # single-use: el segundo intento falla.
        ok2, reason2 = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest)
        self.assertFalse(ok2)
        self.assertEqual(reason2, "http_grant_unknown")

    def test_redeem_rejects_action_mismatch_without_burning_grant(self) -> None:
        store = HttpActionGrantStore()
        digest_x = self._digest("git", "worktree", "remove", "feature-x")
        digest_y = self._digest("git", "worktree", "remove", "feature-y")
        grant_id = str(store.issue(action_kind="git_worktree", action_digest=digest_x)["grant_id"])

        # Replay cruzado: un grant para feature-x no ejecuta feature-y.
        ok, reason = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest_y)
        self.assertFalse(ok)
        self.assertEqual(reason, "http_grant_action_mismatch")
        # El grant NO se quemo: sigue valido para su accion original.
        ok2, _ = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest_x)
        self.assertTrue(ok2)

    def test_redeem_rejects_unknown_and_empty_grant(self) -> None:
        store = HttpActionGrantStore()
        digest = self._digest("git", "worktree", "remove", "feature-x")

        self.assertEqual(
            store.redeem(grant_id="", action_kind="git_worktree", action_digest=digest), (False, "http_grant_missing")
        )
        self.assertEqual(
            store.redeem(grant_id="hgrant_bogus", action_kind="git_worktree", action_digest=digest),
            (False, "http_grant_unknown"),
        )

    def test_expired_grant_is_rejected(self) -> None:
        store = HttpActionGrantStore(ttl_seconds=1)
        digest = self._digest("git", "worktree", "remove", "feature-x")
        grant_id = str(store.issue(action_kind="git_worktree", action_digest=digest)["grant_id"])
        # Forzamos la expiracion manipulando el registro interno (sin dormir).
        store._grants[grant_id].expires_at = "2000-01-01T00:00:00Z"

        ok, reason = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest)
        self.assertFalse(ok)
        self.assertEqual(reason, "http_grant_expired")

    def test_corrupt_expiry_is_fail_closed(self) -> None:
        # Defensa en profundidad: un expires_at no parseable (corrupcion) se trata
        # como expirado, no como valido (fail-closed).
        store = HttpActionGrantStore()
        digest = self._digest("git", "worktree", "remove", "feature-x")
        grant_id = str(store.issue(action_kind="git_worktree", action_digest=digest)["grant_id"])
        store._grants[grant_id].expires_at = "no-es-una-fecha"

        ok, reason = store.redeem(grant_id=grant_id, action_kind="git_worktree", action_digest=digest)
        self.assertFalse(ok)
        self.assertEqual(reason, "http_grant_expired")

    def test_kind_mismatch_is_rejected(self) -> None:
        store = HttpActionGrantStore()
        digest = self._digest("git", "worktree", "remove", "feature-x")
        grant_id = str(store.issue(action_kind="git_worktree", action_digest=digest)["grant_id"])

        ok, reason = store.redeem(grant_id=grant_id, action_kind="tool_run", action_digest=digest)
        self.assertFalse(ok)
        self.assertEqual(reason, "http_grant_action_mismatch")

    def test_store_is_bounded_and_evicts(self) -> None:
        store = HttpActionGrantStore(max_grants=4)
        ids = [
            str(store.issue(action_kind="git_worktree", action_digest=self._digest("a", str(i)))["grant_id"])
            for i in range(8)
        ]

        # El store nunca supera su cota.
        self.assertLessEqual(len(store._grants), 4)
        # Los primeros (mas viejos) fueron evictados; los ultimos siguen.
        ok_last, _ = store.redeem(grant_id=ids[-1], action_kind="git_worktree", action_digest=self._digest("a", "7"))
        self.assertTrue(ok_last)

    def test_digest_binds_kind_and_argv(self) -> None:
        self.assertEqual(
            http_action_digest(action_kind="git_worktree", argv=["git", "worktree", "remove", "x"]),
            http_action_digest(action_kind="git_worktree", argv=("git", "worktree", "remove", "x")),
        )
        self.assertNotEqual(
            http_action_digest(action_kind="git_worktree", argv=["git", "worktree", "remove", "x"]),
            http_action_digest(action_kind="git_worktree", argv=["git", "worktree", "remove", "y"]),
        )
        self.assertNotEqual(
            http_action_digest(action_kind="git_worktree", argv=["x"]),
            http_action_digest(action_kind="tool_run", argv=["x"]),
        )


class ToolStrictGrantTests(unittest.TestCase):
    def _handler(self, store: HttpActionGrantStore | None) -> SimpleNamespace:
        return SimpleNamespace(http_action_grants=store)

    def _spec(self) -> SimpleNamespace:
        return SimpleNamespace(risk_class="SHELL_GIT_WRITE")

    def test_tool_strict_grant_issue_then_redeem(self) -> None:
        store = HttpActionGrantStore()
        handler = self._handler(store)
        args = {"path": ".env", "content": "x"}

        # Sin grant -> emite (428-dict), NO ejecuta.
        blocked = _resolve_tool_strict_grant(handler, tool_name="apply_patch", args=args, body={}, spec=self._spec())
        assert blocked is not None
        self.assertTrue(blocked["requires_approval"])
        self.assertEqual(blocked["approval_method"], "per_action_grant")
        grant_id = str(blocked["approval_grant_id"])
        self.assertTrue(grant_id.startswith("hgrant_"))

        # Con el grant correcto -> None (continua la ejecucion).
        ok = _resolve_tool_strict_grant(
            handler, tool_name="apply_patch", args=args, body={"approval_grant_id": grant_id}, spec=self._spec()
        )
        self.assertIsNone(ok)

        # Single-use: el mismo grant ya no vale.
        blocked2 = _resolve_tool_strict_grant(
            handler, tool_name="apply_patch", args=args, body={"approval_grant_id": grant_id}, spec=self._spec()
        )
        assert blocked2 is not None
        self.assertTrue(blocked2["requires_approval"])

    def test_tool_strict_grant_bound_to_tool_and_args(self) -> None:
        store = HttpActionGrantStore()
        handler = self._handler(store)
        args = {"path": ".env", "content": "x"}
        blocked = _resolve_tool_strict_grant(handler, tool_name="apply_patch", args=args, body={}, spec=self._spec())
        grant_id = str(blocked["approval_grant_id"])  # type: ignore[index]

        # Mismo grant, OTROS args -> rechazado (no ejecuta).
        other = _resolve_tool_strict_grant(
            handler,
            tool_name="apply_patch",
            args={"path": ".env", "content": "MALICIOUS"},
            body={"approval_grant_id": grant_id},
            spec=self._spec(),
        )
        assert other is not None
        self.assertTrue(other["requires_approval"])

    def test_tool_strict_grant_fail_closed_without_store(self) -> None:
        blocked = _resolve_tool_strict_grant(
            self._handler(None), tool_name="apply_patch", args={}, body={}, spec=self._spec()
        )
        assert blocked is not None
        self.assertTrue(blocked["blocked"])
        self.assertIn("approval store", str(blocked["reason"]))

    def test_tool_grant_digest_binds_tool_and_args(self) -> None:
        _, d1 = _tool_action_grant_digest("apply_patch", {"path": "a"})
        _, d2 = _tool_action_grant_digest("apply_patch", {"path": "b"})
        _, d3 = _tool_action_grant_digest("run_shell", {"path": "a"})
        self.assertNotEqual(d1, d2)
        self.assertNotEqual(d1, d3)


if __name__ == "__main__":
    unittest.main()
