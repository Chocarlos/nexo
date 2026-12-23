from __future__ import annotations

import unittest

from nexo.autonomy_policy import AutonomyPolicy, PermissionDecision


class AutonomyPolicyTests(unittest.TestCase):
    def test_safe_auto_autoapproves_read_and_tests(self) -> None:
        policy = AutonomyPolicy("safe_auto")

        self.assertEqual(policy.decide("read_file", paths=("app.py",)).decision, PermissionDecision.AUTO_APPROVE.value)
        self.assertEqual(policy.decide("run_tests").decision, PermissionDecision.AUTO_APPROVE.value)

    def test_write_source_requires_normal_confirmation(self) -> None:
        decision = AutonomyPolicy("safe_auto").decide("write_source_file", paths=("app.py",))

        self.assertEqual(decision.decision, PermissionDecision.CONFIRM.value)

    def test_sensitive_file_requires_strict_confirmation(self) -> None:
        decision = AutonomyPolicy("full_auto_dev").decide("write_source_file", paths=(".env.local",))

        self.assertEqual(decision.decision, PermissionDecision.CONFIRM_STRICT.value)
        self.assertEqual(decision.confirmation_token, ".env.local")

    def test_destructive_or_camouflaged_action_blocks(self) -> None:
        decision = AutonomyPolicy("ci_agent").decide("propose_patch", paths=("app.py",), risk_class="FILE_DELETE")

        self.assertEqual(decision.decision, PermissionDecision.BLOCK.value)


if __name__ == "__main__":
    unittest.main()
