from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.risk_policy import ProjectRiskPolicy, RiskClass


class RiskPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"risk-policy-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.policy = ProjectRiskPolicy.load(self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_regular_file_create_uses_normal_confirmation(self) -> None:
        target = self.root / "chatbot" / "cache.py"
        decision = self.policy.classify_patch_change(target, exists_after=True)

        self.assertEqual(decision.risk_class, RiskClass.FILE_CREATE)
        self.assertEqual(decision.confirmation_policy, "confirm")

    def test_sensitive_file_create_uses_strict_confirmation(self) -> None:
        for relative in (".env", ".env.local", ".github/workflows/ci.yml", "scripts/install.ps1", "bootstrap.cmd"):
            target = self.root / relative
            decision = self.policy.classify_patch_change(target, exists_after=True)
            self.assertEqual(decision.risk_class, RiskClass.FILE_CREATE)
            self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_sensitive_directory_component_uses_strict_confirmation(self) -> None:
        for relative in ("secrets/config.txt", "credentials/settings.txt", "nested/secret/config.py"):
            with self.subTest(relative=relative):
                target = self.root / relative
                decision = self.policy.classify_patch_change(target, exists_after=True)
                self.assertEqual(decision.risk_class, RiskClass.FILE_CREATE)
                self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_credential_files_use_strict_confirmation(self) -> None:
        for relative in (
            ".npmrc",
            ".netrc",
            ".pgpass",
            ".htpasswd",
            "id_rsa",
            "id_ed25519",
            "wp-config.php",
            "certs/server.pem",
            "stores/client.p12",
        ):
            with self.subTest(relative=relative):
                target = self.root / relative
                decision = self.policy.classify_patch_change(target, exists_after=True)
                self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_public_key_and_normal_files_not_strict(self) -> None:
        # No-regresion: la clave PUBLICA (id_rsa.pub) y fuentes normales no se elevan.
        for relative in ("id_rsa.pub", "src/app.py", "README.md"):
            with self.subTest(relative=relative):
                target = self.root / relative
                decision = self.policy.classify_patch_change(target, exists_after=True)
                self.assertNotEqual(decision.confirmation_policy, "confirm_strict")

    def test_delete_classification_exists_for_future_structured_ops(self) -> None:
        target = self.root / "obsolete.py"
        decision = self.policy.classify_patch_change(target, exists_after=False)

        self.assertEqual(decision.risk_class, RiskClass.FILE_DELETE)
        self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_observer_classes_default_to_confirm(self) -> None:
        self.assertEqual(self.policy.decision_for_class(RiskClass.CLIPBOARD_READ).confirmation_policy, "confirm")
        self.assertEqual(self.policy.decision_for_class(RiskClass.WINDOW_READ).confirmation_policy, "confirm")
        self.assertEqual(self.policy.decision_for_class(RiskClass.SCREEN_CAPTURE).confirmation_policy, "confirm")

    def test_unknown_confirmation_policy_is_rejected(self) -> None:
        (self.root / "risk_policy.yaml").write_text("policies:\n  FILE_WRITE: typo_policy\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "confirmation_policy invalida"):
            ProjectRiskPolicy.load(self.root)

    def test_load_uses_packaged_default_when_source_tree_default_is_missing(self) -> None:
        missing_default = self.root / "missing-risk-policy.default.yaml"

        with patch("nexo.risk_policy.source_root_default_path", return_value=missing_default):
            policy = ProjectRiskPolicy.load(self.root)

        self.assertEqual(policy.decision_for_class(RiskClass.FILE_DELETE).confirmation_policy, "confirm_strict")
        self.assertIn("sk-[A-Za-z0-9_-]{8,}", policy.credential_patterns)

    def test_load_falls_back_to_builtin_policy_when_packaged_default_is_missing(self) -> None:
        missing_default = self.root / "missing-risk-policy.default.yaml"

        with (
            patch("nexo.risk_policy.source_root_default_path", return_value=missing_default),
            patch("nexo.risk_policy.read_packaged_default_text", return_value=None),
        ):
            policy = ProjectRiskPolicy.load(self.root)

        self.assertEqual(policy.decision_for_class(RiskClass.READ_ONLY).confirmation_policy, "auto_approve")
        self.assertEqual(policy.decision_for_class(RiskClass.FILE_DELETE).confirmation_policy, "confirm_strict")


if __name__ == "__main__":
    unittest.main()
