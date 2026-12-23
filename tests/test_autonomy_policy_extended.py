from __future__ import annotations

import unittest

from nexo.autonomy_policy import (
    ActionPermission,
    AutonomyPolicy,
    AutonomyProfile,
    PermissionDecision,
)


class TestActionPermissionProperties(unittest.TestCase):
    def test_requires_confirmation_confirm(self) -> None:
        perm = ActionPermission("read_file", PermissionDecision.CONFIRM.value, "reason")
        self.assertTrue(perm.requires_confirmation)

    def test_requires_confirmation_strict(self) -> None:
        perm = ActionPermission("write_file", PermissionDecision.CONFIRM_STRICT.value, "reason")
        self.assertTrue(perm.requires_confirmation)

    def test_not_requires_confirmation_auto(self) -> None:
        perm = ActionPermission("read_file", PermissionDecision.AUTO_APPROVE.value, "reason")
        self.assertFalse(perm.requires_confirmation)

    def test_blocked_property_true(self) -> None:
        perm = ActionPermission("delete", PermissionDecision.BLOCK.value, "reason")
        self.assertTrue(perm.blocked)

    def test_blocked_property_false(self) -> None:
        perm = ActionPermission("read_file", PermissionDecision.AUTO_APPROVE.value, "reason")
        self.assertFalse(perm.blocked)

    def test_to_dict(self) -> None:
        perm = ActionPermission("read_file", PermissionDecision.AUTO_APPROVE.value, "safe", "READ_ONLY", "tok")
        d = perm.to_dict()
        self.assertEqual(d["action_type"], "read_file")
        self.assertEqual(d["decision"], PermissionDecision.AUTO_APPROVE.value)
        self.assertEqual(d["confirmation_token"], "tok")


class TestAutonomyPolicyManualProfile(unittest.TestCase):
    def test_read_action_auto_approved_in_manual(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.MANUAL.value)
        result = policy.decide("read_file")
        self.assertEqual(result.decision, PermissionDecision.AUTO_APPROVE.value)

    def test_write_action_confirm_in_manual(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.MANUAL.value)
        result = policy.decide("apply_patch")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM.value)

    def test_arbitrary_action_confirm_in_manual(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.MANUAL.value)
        result = policy.decide("some_custom_action")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM.value)


class TestAutonomyPolicyPatchPreview(unittest.TestCase):
    def test_propose_patch_auto_approved(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.SAFE_AUTO.value)
        result = policy.decide("propose_patch")
        self.assertEqual(result.decision, PermissionDecision.AUTO_APPROVE.value)


class TestAutonomyPolicyWriteActions(unittest.TestCase):
    def test_full_auto_dev_write_confirm(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.FULL_AUTO_DEV.value)
        result = policy.decide("apply_patch")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM.value)

    def test_ci_agent_write_confirm(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.CI_AGENT.value)
        result = policy.decide("apply_patch")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM.value)


class TestAutonomyPolicyStrictActions(unittest.TestCase):
    def test_strict_action_confirm_strict(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.SAFE_AUTO.value)
        result = policy.decide("git_push")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM_STRICT.value)

    def test_install_dependency_strict(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.FULL_AUTO_DEV.value)
        result = policy.decide("install_dependency")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM_STRICT.value)


class TestAutonomyPolicyAmbiguousAction(unittest.TestCase):
    def test_unknown_action_confirm(self) -> None:
        policy = AutonomyPolicy(AutonomyProfile.SAFE_AUTO.value)
        result = policy.decide("some_unknown_action_xyz")
        self.assertEqual(result.decision, PermissionDecision.CONFIRM.value)


class TestNormalizeProfile(unittest.TestCase):
    def test_high_auto_maps_to_full_auto_dev(self) -> None:
        policy = AutonomyPolicy("high_auto")
        self.assertEqual(policy.profile, AutonomyProfile.FULL_AUTO_DEV.value)

    def test_invalid_profile_maps_to_safe_auto(self) -> None:
        policy = AutonomyPolicy("totally_invalid_profile")
        self.assertEqual(policy.profile, AutonomyProfile.SAFE_AUTO.value)

    def test_empty_maps_to_safe_auto(self) -> None:
        policy = AutonomyPolicy("")
        self.assertEqual(policy.profile, AutonomyProfile.SAFE_AUTO.value)


if __name__ == "__main__":
    unittest.main()
