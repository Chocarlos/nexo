"""I10.3 & I10.4 Packaging, Ed25519 updater/rollback E2E, 6-target matrix, and wheel isolation smoke tests."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_desktop_matrix  # noqa: E402

from nexo import __version__ as NEXO_VERSION  # noqa: E402
from nexo.licensing import LICENSE_PUBLIC_KEYS_ENV  # noqa: E402
from nexo.updater import ReleaseManifest, ReleaseUpdater, _signature_payload  # noqa: E402


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _sign_manifest(private_key, manifest_fields: dict[str, object], *, key_id: str) -> dict[str, object]:
    unsigned = ReleaseManifest.from_object({**manifest_fields, "signed": False})
    payload = _signature_payload(unsigned)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = _b64url(private_key.sign(canonical))
    return {**manifest_fields, "signed": True, "key_id": key_id, "signature": sig}


class UpdaterRollbackAndPackagingE2ETests(unittest.TestCase):
    def test_release_version_1_0_0_synchronized_across_product_surfaces(self) -> None:
        self.assertEqual(NEXO_VERSION, "1.0.0")
        pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(pyproject_text, r'(?m)^version\s*=\s*"1\.0\.0"')

        desktop_pkg = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(desktop_pkg.get("version"), "1.0.0")

        lock_pkg = json.loads((ROOT / "desktop" / "package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock_pkg.get("version"), "1.0.0")
        self.assertEqual(lock_pkg.get("packages", {}).get("", {}).get("version"), "1.0.0")

        changelog_text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [1.0.0]", changelog_text)

    def test_desktop_target_matrix_declares_all_six_targets_with_macos_manual(self) -> None:
        targets = check_desktop_matrix.validate_matrix()
        self.assertEqual(len(targets), 6)
        by_id = {entry["id"]: entry for entry in targets}
        self.assertEqual(
            set(by_id),
            {"windows-x64", "windows-arm64", "macos-x64", "macos-arm64", "linux-x64", "linux-arm64"},
        )
        self.assertEqual(by_id["macos-x64"]["ci"], "manual")
        for push_id in ("windows-x64", "windows-arm64", "macos-arm64", "linux-x64", "linux-arm64"):
            self.assertEqual(by_id[push_id]["ci"], "push")

        push_matrix = check_desktop_matrix.github_matrix(targets)
        self.assertEqual(len(push_matrix["include"]), 5)  # type: ignore[arg-type]
        manual_matrix = check_desktop_matrix.github_matrix(targets, manual_target="macos-x64")
        self.assertEqual(len(manual_matrix["include"]), 1)  # type: ignore[arg-type]
        self.assertEqual(manual_matrix["include"][0]["target"], "macos-x64")  # type: ignore[index]

    def test_ed25519_signed_upgrade_preserves_user_data_and_rolls_back_on_swap_failure_or_rollback(self) -> None:
        ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
        serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
        private_key = ed25519.Ed25519PrivateKey.generate()
        public_raw = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        other_key = ed25519.Ed25519PrivateKey.generate()

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_root = root / "install"
            user_data = root / "user_data"
            install_root.mkdir()
            user_data.mkdir()

            (install_root / "app.py").write_text("VERSION = '1.0.0'\n", encoding="utf-8")
            (user_data / "project.json").write_text('{"name":"demo","v":1}\n', encoding="utf-8")
            (user_data / "blob.bin").write_bytes(b"\x00\x01\x02NEXO")
            data_hashes_before = {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(user_data.iterdir())
            }

            archive = root / "nexo-1.1.0.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("payload/app.py", "VERSION = '1.1.0'\n")
                bundle.writestr("payload/assets/manifest.json", '{"version":"1.1.0"}\n')
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()

            base_manifest = {
                "product": "nexo-agent",
                "version": "1.1.0",
                "channel": "stable",
                "archive_sha256": digest,
                "platforms": ["any"],
                "architectures": ["any"],
            }
            good_manifest = root / "release-1.1.0.json"
            good_manifest.write_text(
                json.dumps(_sign_manifest(private_key, base_manifest, key_id="qa-ed25519")),
                encoding="utf-8",
            )
            bad_sig_manifest = root / "bad-sig.json"
            bad_sig_manifest.write_text(
                json.dumps(_sign_manifest(other_key, base_manifest, key_id="qa-ed25519")),
                encoding="utf-8",
            )

            env = {LICENSE_PUBLIC_KEYS_ENV: json.dumps({"qa-ed25519": _b64url(public_raw)})}
            with mock.patch.dict(os.environ, env):
                updater = ReleaseUpdater(install_root, current_version="1.0.0")

                # 1) Wrong signature must fail cleanly before altering install_root
                with self.assertRaisesRegex(ValueError, "firma del release invalida"):
                    updater.apply(archive, bad_sig_manifest)
                self.assertEqual((install_root / "app.py").read_text(encoding="utf-8"), "VERSION = '1.0.0'\n")

                # 2) Simulated crash during atomic swap must restore backup v1.0.0 automatically
                real_replace = os.replace
                replace_calls = {"count": 0}

                def _fail_second_replace(src: object, dst: object) -> None:
                    replace_calls["count"] += 1
                    if replace_calls["count"] == 2:
                        raise OSError("simulated failure replacing install_root")
                    real_replace(src, dst)  # type: ignore[arg-type]

                with mock.patch("os.replace", side_effect=_fail_second_replace):
                    with self.assertRaises(OSError):
                        updater.apply(archive, good_manifest)
                self.assertEqual((install_root / "app.py").read_text(encoding="utf-8"), "VERSION = '1.0.0'\n")

                # 3) Clean signed upgrade succeeds, preserves user data hashes, and supports restart rollback
                check = updater.apply(archive, good_manifest)
                self.assertEqual(check.signature_status, "valid")
                self.assertEqual(check.archive_sha256, digest)
                self.assertEqual((install_root / "app.py").read_text(encoding="utf-8"), "VERSION = '1.1.0'\n")
                self.assertEqual(
                    {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(user_data.iterdir())},
                    data_hashes_before,
                )

                # Restart updater as v1.1.0 and trigger rollback
                restarted = ReleaseUpdater(install_root, current_version="1.1.0")
                restarted.rollback("1.1.0")
                self.assertEqual((install_root / "app.py").read_text(encoding="utf-8"), "VERSION = '1.0.0'\n")
                self.assertEqual(
                    {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(user_data.iterdir())},
                    data_hashes_before,
                )

    def test_wheel_smoke_executes_version_doctor_and_readonly_exec_outside_checkout(self) -> None:
        import subprocess

        import smoke_clean_wheel

        pytest.importorskip("build")
        with TemporaryDirectory() as dist_tmp:
            dist_dir = Path(dist_tmp) / "dist"
            subprocess.run(
                [sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(dist_dir)],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            wheels = list(dist_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1)
            self.assertIn(NEXO_VERSION, wheels[0].name)

            receipt = smoke_clean_wheel.run_offline_wheel_target_smoke(
                wheel_path=wheels[0],
                expected_version=NEXO_VERSION,
            )
        self.assertIn(NEXO_VERSION, str(receipt["version_output"]))
        self.assertIn(receipt["doctor_status"], {"OK", "WARN"})
        self.assertEqual(receipt["exec_schema"], "nexo.exec/1")
        self.assertEqual(receipt["exec_status"], "completed")
        self.assertTrue(len(str(receipt["wheel_sha256"])) == 64)


if __name__ == "__main__":
    unittest.main()
