from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_desktop_dist  # noqa: E402
import desktop_signing  # noqa: E402
import generate_desktop_brand  # noqa: E402
import smoke_desktop_installer  # noqa: E402
import smoke_desktop_packaged  # noqa: E402
import smoke_desktop_upgrade  # noqa: E402


class DesktopReleaseSigningTests(unittest.TestCase):
    def setUp(self) -> None:
        registry = mock.patch("smoke_desktop_installer.product_installations", return_value=set())
        registry.start()
        self.addCleanup(registry.stop)
        # Las rutas por defecto (desktop/release*, desktop/ para la config temporal de
        # electron-builder) apuntan a un arbol temporal: ningun test escribe
        # release-mode.json ni manifiestos en el repo real.
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        desktop = Path(tmp.name).resolve() / "repo" / "desktop"
        desktop.mkdir(parents=True)
        patcher = mock.patch.multiple(
            build_desktop_dist,
            REPO_ROOT=desktop.parent,
            DESKTOP_DIR=desktop,
            RELEASE_DIR=desktop / "release",
            RELEASE_DEV_DIR=desktop / "release-dev",
            RELEASE_UNSIGNED_DIR=desktop / "release-unsigned",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unsigned_release_has_distinct_metadata_hashes_and_installer(self) -> None:
        import hashlib

        with TemporaryDirectory() as tmp:
            release = Path(tmp) / "release-unsigned"

            def fake_copy(source, destination):
                destination.mkdir(parents=True)
                (destination / "Nexo Desktop-0.1.0-x64.exe").write_bytes(b"installer")
                sidecar = destination / "win-unpacked/resources/bin"
                sidecar.mkdir(parents=True)
                (sidecar / "nexo-bridge.exe.manifest.json").write_text('{"reproducible":true}', encoding="utf-8")

            with (
                mock.patch("build_desktop_dist.generate_brand_assets"),
                mock.patch("build_desktop_dist._run") as run,
                mock.patch("build_desktop_dist._copy_artifacts", side_effect=fake_copy),
                mock.patch("build_desktop_dist.assert_signing_ready") as signing,
                mock.patch("build_desktop_dist.is_windows", return_value=True),
            ):
                self.assertEqual(build_desktop_dist.main(["--unsigned-release", "--output-dir", str(release)]), 0)
                signing.assert_not_called()
                self.assertFalse(any("--dir" in call.args[0] for call in run.call_args_list))
            metadata = json.loads((release / "release-mode.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["mode"], "unsigned-release")
            self.assertFalse(metadata["signed"])
            self.assertTrue(metadata["distributable"])
            for line in (release / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
                digest, path = line.split("  ", 1)
                self.assertEqual(digest, hashlib.sha256((release / path).read_bytes()).hexdigest())
            self.assertIn("nexo-bridge.exe.manifest.json", (release / "SHA256SUMS.txt").read_text(encoding="utf-8"))

    def test_release_modes_cannot_be_mixed_or_skip_installer(self) -> None:
        for args in (
            ["--unsigned-release", "--unsigned-dev"],
            ["--unsigned-release", "--require-signed"],
            ["--unsigned-release", "--dir"],
        ):
            with self.subTest(args=args), self.assertRaises(SystemExit) as raised:
                build_desktop_dist.main(args)
            self.assertEqual(raised.exception.code, 2)

    def test_copy_preserves_nonbuild_files(self) -> None:
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "build"
            destination = Path(tmp) / "notes"
            source.mkdir()
            destination.mkdir()
            note = destination / "important.txt"
            note.write_text("conservar", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ajenos"):
                build_desktop_dist._copy_artifacts(source, destination)
            self.assertEqual(note.read_text(encoding="utf-8"), "conservar")

    def _trusted_policy(self) -> desktop_signing.VerificationPolicy:
        return desktop_signing.VerificationPolicy(expected_thumbprints=("ABCDEF",))

    def test_generated_icon_is_valid_ico_container(self) -> None:
        with TemporaryDirectory() as tmp:
            icon = generate_desktop_brand.build_ico(Path(tmp) / "icon.ico")
            raw = icon.read_bytes()

        reserved, icon_type, count = struct.unpack("<HHH", raw[:6])
        self.assertEqual((reserved, icon_type), (0, 1))
        self.assertGreaterEqual(count, 1)
        self.assertGreater(len(raw), 1024)

    def test_release_artifacts_include_installer_native_binaries_main_exe_and_sidecar(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            (release / "win-unpacked" / "resources" / "bin").mkdir(parents=True)
            (release / "win-unpacked" / "resources" / "bin" / "nexo-bridge.exe").write_text("", encoding="utf-8")
            (release / "win-unpacked" / "Nexo Desktop.exe").write_text("", encoding="utf-8")
            (release / "win-unpacked" / "ffmpeg.dll").write_text("", encoding="utf-8")
            (release / "win-unpacked" / "native.node").write_text("", encoding="utf-8")
            (release / "Nexo Desktop-0.1.0-x64.exe").write_text("", encoding="utf-8")

            artifacts = desktop_signing.release_artifacts(release)

        self.assertEqual(artifacts[0].name, "Nexo Desktop-0.1.0-x64.exe")
        self.assertTrue(any(path.name == "Nexo Desktop.exe" for path in artifacts))
        self.assertTrue(any(path.name == "nexo-bridge.exe" for path in artifacts))
        self.assertTrue(any(path.name == "ffmpeg.dll" for path in artifacts))
        self.assertTrue(any(path.name == "native.node" for path in artifacts))

    def test_assert_release_signed_requires_installer_when_requested(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            (release / "win-unpacked" / "resources" / "bin").mkdir(parents=True)
            (release / "win-unpacked" / "resources" / "bin" / "nexo-bridge.exe").write_text("", encoding="utf-8")
            (release / "win-unpacked" / "Nexo Desktop.exe").write_text("", encoding="utf-8")

            def fake_status(path: Path, **_kwargs: object) -> desktop_signing.SignatureStatus:
                if "*" in str(path):
                    return desktop_signing.SignatureStatus(path, "MISSING", "instalador no encontrado")
                return desktop_signing.SignatureStatus(path, "Valid", thumbprint="ABCDEF")

            with mock.patch("desktop_signing.authenticode_status", side_effect=fake_status):
                with self.assertRaises(desktop_signing.SigningError) as raised:
                    desktop_signing.assert_release_signed(
                        release,
                        include_installer=True,
                        policy=self._trusted_policy(),
                    )

        self.assertIn("MISSING", str(raised.exception))
        self.assertIn("Nexo Desktop-*-*.exe", str(raised.exception))

    def test_assert_release_signed_rejects_any_unsigned_artifact(self) -> None:
        statuses = (
            desktop_signing.SignatureStatus(Path("installer.exe"), "Valid", thumbprint="ABCDEF"),
            desktop_signing.SignatureStatus(Path("Nexo Desktop.exe"), "NotSigned", "unsigned"),
        )
        with mock.patch("desktop_signing.verify_release_signatures", return_value=statuses):
            with self.assertRaises(desktop_signing.SigningError) as raised:
                desktop_signing.assert_release_signed(Path("release"), policy=self._trusted_policy())

        self.assertIn("NotSigned", str(raised.exception))
        self.assertIn("Nexo Desktop.exe", str(raised.exception))

    def test_valid_authenticode_without_expected_identity_is_rejected(self) -> None:
        status = desktop_signing.SignatureStatus(
            Path("installer.exe"),
            "Valid",
            subject="CN=Nexo",
            thumbprint="ABCDEF",
        )

        hardened = desktop_signing._apply_verification_policy(status, desktop_signing.VerificationPolicy())

        self.assertEqual(hardened.status, "ExpectedSignerMissing")

    def test_expected_thumbprint_rejects_unexpected_signer(self) -> None:
        status = desktop_signing.SignatureStatus(
            Path("installer.exe"),
            "Valid",
            subject="CN=Nexo",
            thumbprint="BADBAD",
        )

        hardened = desktop_signing._apply_verification_policy(status, self._trusted_policy())

        self.assertEqual(hardened.status, "UnexpectedSigner")
        self.assertIn("ABCDEF", hardened.message)

    def test_expected_publisher_requires_subject_match(self) -> None:
        policy = desktop_signing.VerificationPolicy(expected_publishers=("CN=Nexo",))
        trusted = desktop_signing.SignatureStatus(
            Path("installer.exe"),
            "Valid",
            subject="CN=Nexo Desktop Release, O=Nexo",
            thumbprint="ABCDEF",
        )
        untrusted = desktop_signing.SignatureStatus(
            Path("installer.exe"),
            "Valid",
            subject="CN=Other Publisher",
            thumbprint="ABCDEF",
        )

        self.assertTrue(desktop_signing._apply_verification_policy(trusted, policy).valid)
        self.assertEqual(desktop_signing._apply_verification_policy(untrusted, policy).status, "UnexpectedSigner")

    def test_expected_thumbprint_requires_readable_signer_thumbprint(self) -> None:
        status = desktop_signing.SignatureStatus(Path("installer.exe"), "Valid", subject="CN=Nexo")

        hardened = desktop_signing._apply_verification_policy(status, self._trusted_policy())

        self.assertEqual(hardened.status, "SignerIdentityUnavailable")
        self.assertIn("thumbprint", hardened.message)

    def test_expected_publisher_requires_readable_signer_subject(self) -> None:
        status = desktop_signing.SignatureStatus(Path("installer.exe"), "Valid", thumbprint="ABCDEF")
        policy = desktop_signing.VerificationPolicy(expected_publishers=("CN=Nexo",))

        hardened = desktop_signing._apply_verification_policy(status, policy)

        self.assertEqual(hardened.status, "SignerIdentityUnavailable")
        self.assertIn("publisher", hardened.message)

    def test_verification_policy_from_env_uses_expected_identity_and_revocation(self) -> None:
        env = {
            "NEXO_WIN_EXPECTED_CERT_SHA1": "ab cd ef",
            "NEXO_WIN_EXPECTED_PUBLISHER": "CN=Nexo",
            "NEXO_WIN_VERIFY_REVOCATION": "offline",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            policy = desktop_signing.VerificationPolicy.from_env()

        self.assertEqual(policy.expected_thumbprints, ("ABCDEF",))
        self.assertEqual(policy.expected_publishers, ("CN=Nexo",))
        self.assertEqual(policy.revocation, "offline")

    def test_verification_policy_falls_back_to_signing_identity_env(self) -> None:
        env = {
            "NEXO_WIN_CERT_SHA1": "aa:bb:cc",
            "NEXO_WIN_CERT_SUBJECT_NAME": "CN=Nexo Signing",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            policy = desktop_signing.VerificationPolicy.from_env()

        self.assertEqual(policy.expected_thumbprints, ("AABBCC",))
        self.assertEqual(policy.expected_publishers, ("CN=Nexo Signing",))

    def test_revocation_policy_flags_are_explicit(self) -> None:
        self.assertEqual(
            desktop_signing._revocation_flags("chain"),
            (desktop_signing.WTD_REVOKE_WHOLECHAIN, desktop_signing.WTD_DISABLE_MD2_MD4),
        )
        self.assertEqual(
            desktop_signing._revocation_flags("offline"),
            (
                desktop_signing.WTD_REVOKE_WHOLECHAIN,
                desktop_signing.WTD_DISABLE_MD2_MD4 | desktop_signing.WTD_CACHE_ONLY_URL_RETRIEVAL,
            ),
        )
        self.assertEqual(
            desktop_signing._revocation_flags("none"),
            (desktop_signing.WTD_REVOKE_NONE, desktop_signing.WTD_DISABLE_MD2_MD4),
        )

    def test_invalid_revocation_policy_fails_loudly(self) -> None:
        with mock.patch.dict("os.environ", {"NEXO_WIN_VERIFY_REVOCATION": "eventually"}, clear=True):
            with self.assertRaises(desktop_signing.SigningError) as raised:
                desktop_signing.VerificationPolicy.from_env()

        self.assertIn("chain, offline/cache-only o none", str(raised.exception))

    def test_success_output_includes_revocation_policy(self) -> None:
        status = desktop_signing.SignatureStatus(
            Path("Nexo Desktop.exe"),
            "Valid",
            subject="CN=Nexo",
            thumbprint="ABCDEF",
        )

        with mock.patch("builtins.print") as printed:
            desktop_signing._print_statuses((status,), policy=self._trusted_policy())

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("Valid: Nexo Desktop.exe", output)
        self.assertIn("[revocation=chain]", output)
        self.assertNotIn("WARNING", output)

    def test_degraded_revocation_policy_warns_on_success_output(self) -> None:
        status = desktop_signing.SignatureStatus(Path("Nexo Desktop.exe"), "Valid", thumbprint="ABCDEF")
        policy = desktop_signing.VerificationPolicy(expected_thumbprints=("ABCDEF",), revocation="offline")

        with mock.patch("builtins.print") as printed:
            desktop_signing._print_statuses((status,), policy=policy)

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("WARNING: revocation policy degraded", output)
        self.assertIn("[revocation=offline]", output)

    def test_signing_identity_requires_real_certificate_configuration(self) -> None:
        with TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {}, clear=True):
                with self.assertRaises(desktop_signing.SigningError):
                    desktop_signing._signing_identity_args(Path(tmp))

    def test_signing_identity_args_cover_configured_sources_and_precedence(self) -> None:
        with TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            pfx = temp_dir / "release.pfx"
            pfx.write_bytes(b"fake-pfx")

            cases = (
                ({"NEXO_WIN_CERT_SHA1": "AABBCC", "NEXO_WIN_CERT_SUBJECT_NAME": "CN=Ignored"}, ["/sha1", "AABBCC"]),
                ({"NEXO_WIN_CERT_SUBJECT_NAME": "CN=Nexo"}, ["/n", "CN=Nexo"]),
                (
                    {
                        "WIN_CSC_LINK": str(pfx),
                        "WIN_CSC_KEY_PASSWORD": "secret",
                    },
                    ["/f", str(pfx), "/p", "secret"],
                ),
                ({"NEXO_WIN_CERT_AUTO_SELECT": "1"}, ["/a"]),
            )
            for env, expected in cases:
                with self.subTest(env=env), mock.patch.dict("os.environ", env, clear=True):
                    self.assertEqual(desktop_signing._signing_identity_args(temp_dir), expected)

    def test_signing_readiness_reports_missing_identity(self) -> None:
        with (
            mock.patch.dict("os.environ", {"NEXO_WIN_EXPECTED_CERT_SHA1": "ABCDEF"}, clear=True),
            mock.patch("desktop_signing.is_windows", return_value=True),
            mock.patch("desktop_signing.find_signtool", return_value=Path("signtool.exe")),
        ):
            readiness = desktop_signing.signing_readiness()

        self.assertFalse(readiness.ready)
        self.assertEqual(readiness.status, "SigningIdentityMissing")
        self.assertIn("NEXO_WIN_CERT_SHA1", readiness.message)
        self.assertIn("ABCDEF", readiness.expected_identity)

    def test_signing_readiness_accepts_thumbprint_identity_as_expected_signer(self) -> None:
        with (
            mock.patch.dict("os.environ", {"NEXO_WIN_CERT_SHA1": "ab cd ef"}, clear=True),
            mock.patch("desktop_signing.is_windows", return_value=True),
            mock.patch("desktop_signing.find_signtool", return_value=Path("signtool.exe")),
        ):
            readiness = desktop_signing.signing_readiness()

        self.assertTrue(readiness.ready)
        self.assertEqual(readiness.status, "Ready")
        self.assertEqual(readiness.identity_source, "NEXO_WIN_CERT_SHA1:ABCDEF")
        self.assertIn("ABCDEF", readiness.expected_identity)

    def test_signing_readiness_requires_expected_identity_for_pfx(self) -> None:
        with TemporaryDirectory() as tmp:
            pfx = Path(tmp) / "release.pfx"
            pfx.write_bytes(b"fake-pfx")
            with (
                mock.patch.dict("os.environ", {"WIN_CSC_LINK": str(pfx)}, clear=True),
                mock.patch("desktop_signing.is_windows", return_value=True),
                mock.patch("desktop_signing.find_signtool", return_value=Path("signtool.exe")),
            ):
                readiness = desktop_signing.signing_readiness()

        self.assertFalse(readiness.ready)
        self.assertEqual(readiness.status, "ExpectedSignerMissing")
        self.assertEqual(readiness.identity_source, "WIN_CSC_LINK:PFX:release.pfx")
        self.assertIn("NEXO_WIN_EXPECTED_CERT_SHA1", readiness.message)

    def test_signing_readiness_auto_select_requires_available_code_signing_cert(self) -> None:
        env = {
            "NEXO_WIN_CERT_AUTO_SELECT": "1",
            "NEXO_WIN_EXPECTED_PUBLISHER": "CN=Nexo",
        }
        with (
            mock.patch.dict("os.environ", env, clear=True),
            mock.patch("desktop_signing.is_windows", return_value=True),
            mock.patch("desktop_signing.find_signtool", return_value=Path("signtool.exe")),
            mock.patch("desktop_signing._auto_select_certificate_available", return_value=False),
        ):
            readiness = desktop_signing.signing_readiness()

        self.assertFalse(readiness.ready)
        self.assertEqual(readiness.status, "CodeSigningCertificateMissing")
        self.assertIn("CurrentUser\\My", readiness.message)

    def test_signing_readiness_cli_returns_nonzero_when_not_ready(self) -> None:
        readiness = desktop_signing.SigningReadiness(
            ready=False,
            status="SigningIdentityMissing",
            message="missing",
            signtool="signtool.exe",
        )

        with mock.patch("desktop_signing.signing_readiness", return_value=readiness), mock.patch("builtins.print"):
            self.assertEqual(desktop_signing.main(["readiness"]), 2)

    def test_file_uri_pfx_resolves_existing_certificate_path(self) -> None:
        with TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            pfx = temp_dir / "release cert.pfx"
            pfx.write_bytes(b"fake-pfx")
            with mock.patch.dict("os.environ", {"WIN_CSC_LINK": pfx.resolve().as_uri()}, clear=True):
                resolved = desktop_signing._pfx_from_env(temp_dir)

        self.assertEqual(resolved, pfx.resolve())

    def test_file_uri_pfx_missing_path_raises_signing_error(self) -> None:
        with TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            missing = temp_dir / "missing cert.pfx"
            with mock.patch.dict("os.environ", {"WIN_CSC_LINK": missing.resolve().as_uri()}, clear=True):
                with self.assertRaises(desktop_signing.SigningError) as raised:
                    desktop_signing._pfx_from_env(temp_dir)

        self.assertIn("file:// inexistente", str(raised.exception))

    def test_pfx_from_env_accepts_base64_certificate_payload(self) -> None:
        payload = b"fake-pfx-bytes"
        raw = "ZmFrZS1wZngtYnl0ZXM="
        with TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            with mock.patch.dict("os.environ", {"WIN_CSC_LINK": raw}, clear=True):
                pfx = desktop_signing._pfx_from_env(temp_dir)
            self.assertIsNotNone(pfx)
            assert pfx is not None
            self.assertEqual(pfx.name, "nexo-codesign.pfx")
            self.assertEqual(pfx.read_bytes(), payload)

    def test_pfx_from_env_rejects_non_path_non_base64_value(self) -> None:
        with TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"WIN_CSC_LINK": "not a path and not base64"}, clear=True):
                with self.assertRaises(desktop_signing.SigningError) as raised:
                    desktop_signing._pfx_from_env(Path(tmp))

        self.assertIn("base64 valido", str(raised.exception))

    def test_windows_file_uri_pfx_strips_drive_leading_slash_before_error(self) -> None:
        with TemporaryDirectory() as tmp:
            with (
                mock.patch.dict("os.environ", {"WIN_CSC_LINK": "file:///C:/missing/cert.pfx"}, clear=True),
                mock.patch("desktop_signing.is_windows", return_value=True),
            ):
                with self.assertRaises(desktop_signing.SigningError) as raised:
                    desktop_signing._pfx_from_env(Path(tmp))

        self.assertIn("C:", str(raised.exception))
        self.assertNotIn("/C:", str(raised.exception))

    def test_windows_file_uri_pfx_accepts_drive_in_authority_before_error(self) -> None:
        with TemporaryDirectory() as tmp:
            with (
                mock.patch.dict("os.environ", {"WIN_CSC_LINK": "file://C:/missing/cert.pfx"}, clear=True),
                mock.patch("desktop_signing.is_windows", return_value=True),
            ):
                with self.assertRaises(desktop_signing.SigningError) as raised:
                    desktop_signing._pfx_from_env(Path(tmp))

        self.assertIn("C:", str(raised.exception))
        self.assertNotIn("//C:", str(raised.exception))

    def test_unsigned_dev_builder_config_disables_signing_and_sets_output(self) -> None:
        output = Path("C:/temporary output")
        config = build_desktop_dist._builder_config_text(require_signed=False, output_dir=output)

        self.assertIn(f"output: {json.dumps(str(output))}", config)
        self.assertIn("forceCodeSigning: false", config)
        self.assertIn("signAndEditExecutable: true", config)
        self.assertIn("signExecutable: false", config)
        self.assertNotIn("certificateSha1:", config)

    def test_release_builder_config_injects_supported_certificate_keys(self) -> None:
        env = {
            "NEXO_WIN_CERT_SHA1": "AABBCC",
            "NEXO_WIN_CERT_SUBJECT_NAME": "CN=Nexo Signing",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            config = build_desktop_dist._builder_config_text(
                require_signed=True,
                output_dir=Path("release"),
            )

        self.assertIn("forceCodeSigning: true", config)
        self.assertIn("signAndEditExecutable: true", config)
        self.assertIn("signExecutable: true", config)
        self.assertIn('certificateSha1: "AABBCC"', config)
        self.assertIn('certificateSubjectName: "CN=Nexo Signing"', config)

    def test_selected_release_dir_defaults_match_mode_defaults(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(
                build_desktop_dist._selected_release_dir(require_signed=True, output_dir=None),
                build_desktop_dist.RELEASE_DIR,
            )
            self.assertEqual(
                build_desktop_dist._selected_release_dir(require_signed=False, output_dir=None),
                build_desktop_dist.RELEASE_DEV_DIR,
            )

    def test_selected_release_dir_uses_mode_specific_env_vars(self) -> None:
        with TemporaryDirectory() as tmp:
            signed = Path(tmp) / "signed-release"
            unsigned = Path(tmp) / "unsigned-release"
            env = {
                "NEXO_DESKTOP_RELEASE_DIR": str(signed),
                "NEXO_DESKTOP_RELEASE_DEV_DIR": str(unsigned),
            }
            with mock.patch.dict("os.environ", env, clear=True):
                self.assertEqual(
                    build_desktop_dist._selected_release_dir(require_signed=True, output_dir=None),
                    signed.resolve(),
                )
                self.assertEqual(
                    build_desktop_dist._selected_release_dir(require_signed=False, output_dir=None),
                    unsigned.resolve(),
                )

    def test_remove_existing_retries_windows_transient_lock(self) -> None:
        class WindowsSharingViolation(OSError):
            winerror = 32

        with TemporaryDirectory() as tmp:
            release = Path(tmp) / "release-dev"
            release.mkdir()
            sleep = mock.Mock()
            remove_calls: list[Path] = []

            def fake_rmtree(path: Path) -> None:
                remove_calls.append(path)
                if len(remove_calls) == 1:
                    raise WindowsSharingViolation("file used by another process")

            with (
                mock.patch("build_desktop_dist._is_windowsish", return_value=True),
                mock.patch("build_desktop_dist.shutil.rmtree", side_effect=fake_rmtree),
            ):
                build_desktop_dist._remove_existing(release, retry_delays=(0.01, 0.02), sleep=sleep)

        self.assertEqual(remove_calls, [release, release])
        sleep.assert_called_once_with(0.01)

    def test_remove_existing_reports_actionable_error_after_retries_exhausted(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp) / "release"
            release.mkdir()
            sleep = mock.Mock()
            locked = PermissionError(13, "file used by another process", str(release / "app.asar"))

            with (
                mock.patch("build_desktop_dist._is_windowsish", return_value=True),
                mock.patch("build_desktop_dist.shutil.rmtree", side_effect=locked) as rmtree,
                self.assertRaises(RuntimeError) as raised,
            ):
                build_desktop_dist._remove_existing(release, retry_delays=(0.01, 0.02), sleep=sleep)

        message = str(raised.exception)
        self.assertEqual(rmtree.call_count, 3)
        self.assertEqual([call.args for call in sleep.call_args_list], [(0.01,), (0.02,)])
        self.assertIn(str(release), message)
        self.assertIn("release directory", message)
        self.assertIn("locked", message)
        self.assertIn("Nexo Desktop/Electron", message)
        self.assertIn("Explorer", message)
        self.assertIn("antivirus", message)
        self.assertIn("rerun", message)

    def test_unsigned_dev_build_uses_release_dev_directory(self) -> None:
        copied_to: list[Path] = []

        def fake_copy(_source: Path, destination: Path) -> None:
            copied_to.append(destination)

        with (
            mock.patch("build_desktop_dist.generate_brand_assets") as generate_brand_assets,
            mock.patch("build_desktop_dist._run"),
            mock.patch("build_desktop_dist._copy_artifacts", side_effect=fake_copy),
            mock.patch("build_desktop_dist.is_windows", return_value=False),
            mock.patch.dict("os.environ", {}, clear=True),
        ):
            self.assertEqual(build_desktop_dist.main(["--dir", "--unsigned-dev"]), 0)

        generate_brand_assets.assert_called_once_with()
        self.assertEqual(copied_to, [build_desktop_dist.RELEASE_DEV_DIR])

    def test_release_build_uses_release_directory(self) -> None:
        copied_to: list[Path] = []

        def fake_copy(_source: Path, destination: Path) -> None:
            copied_to.append(destination)

        with (
            mock.patch("build_desktop_dist.generate_brand_assets"),
            mock.patch("build_desktop_dist._run"),
            mock.patch("build_desktop_dist._copy_artifacts", side_effect=fake_copy),
            mock.patch("build_desktop_dist.is_windows", return_value=False),
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch("builtins.print") as printed,
        ):
            self.assertEqual(build_desktop_dist.main(["--dir", "--require-signed"]), 0)

        self.assertEqual(copied_to, [build_desktop_dist.RELEASE_DIR])
        output = " ".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("Windows Authenticode es el primary release gate", output)

    def test_unsigned_dev_build_respects_cli_output_dir(self) -> None:
        copied_to: list[Path] = []

        def fake_copy(_source: Path, destination: Path) -> None:
            copied_to.append(destination)

        with TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "nexo-dev-artifacts"
            selected_dir = output_dir.resolve()
            with (
                mock.patch("build_desktop_dist.generate_brand_assets"),
                mock.patch("build_desktop_dist._run"),
                mock.patch("build_desktop_dist._copy_artifacts", side_effect=fake_copy),
                mock.patch("build_desktop_dist.is_windows", return_value=False),
                mock.patch.dict("os.environ", {}, clear=True),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(
                    build_desktop_dist.main(["--dir", "--unsigned-dev", "--output-dir", str(output_dir)]),
                    0,
                )

        self.assertEqual(copied_to, [selected_dir])
        output = " ".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn(f"DEV UNSIGNED: {selected_dir}", output)
        self.assertIn(f"listo: {selected_dir}", output)

    def test_signed_build_respects_cli_output_dir_for_windows_signing_gate(self) -> None:
        copied_to: list[Path] = []

        def fake_copy(_source: Path, destination: Path) -> None:
            copied_to.append(destination)

        with TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "nexo-signed-artifacts"
            selected_dir = output_dir.resolve()
            artifacts = (selected_dir / "win-unpacked" / "Nexo Desktop.exe",)
            with (
                mock.patch("build_desktop_dist.generate_brand_assets"),
                mock.patch("build_desktop_dist._run"),
                mock.patch("build_desktop_dist._copy_artifacts", side_effect=fake_copy),
                mock.patch("build_desktop_dist.is_windows", return_value=True),
                mock.patch("build_desktop_dist.assert_signing_ready") as signing_ready,
                mock.patch("build_desktop_dist.sign_windows_file") as sign_sidecar,
                mock.patch("build_desktop_dist.release_artifacts", return_value=artifacts) as release_artifacts,
                mock.patch("build_desktop_dist.sign_windows_files") as sign_artifacts,
                mock.patch("build_desktop_dist.assert_release_signed") as assert_signed,
                mock.patch.dict("os.environ", {}, clear=True),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(
                    build_desktop_dist.main(["--dir", "--require-signed", "--output-dir", str(output_dir)]),
                    0,
                )

        self.assertEqual(copied_to, [selected_dir])
        signing_ready.assert_called_once_with()
        sign_sidecar.assert_called_once()
        release_artifacts.assert_called_once_with(selected_dir, include_installer=False)
        sign_artifacts.assert_called_once_with(artifacts)
        assert_signed.assert_called_once_with(selected_dir, include_installer=False)
        output = " ".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn(f"listo: {selected_dir}", output)

    def test_signed_windows_build_fails_fast_when_signing_is_not_ready(self) -> None:
        with (
            mock.patch("build_desktop_dist.generate_brand_assets") as generate_brand_assets,
            mock.patch("build_desktop_dist._run") as run,
            mock.patch("build_desktop_dist.is_windows", return_value=True),
            mock.patch(
                "build_desktop_dist.assert_signing_ready",
                side_effect=desktop_signing.SigningError("SigningIdentityMissing: missing"),
            ) as signing_ready,
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch("sys.stderr"),
        ):
            self.assertEqual(build_desktop_dist.main(["--dir", "--require-signed"]), 2)

        signing_ready.assert_called_once_with()
        generate_brand_assets.assert_not_called()
        run.assert_not_called()

    def test_installer_smoke_skips_or_fails_honestly_without_installer(self) -> None:
        with TemporaryDirectory() as tmp:
            with mock.patch("smoke_desktop_installer.is_windows", return_value=True), mock.patch("builtins.print"):
                self.assertEqual(smoke_desktop_installer.main(["--release-dir", tmp]), 0)
                self.assertEqual(
                    smoke_desktop_installer.main(["--release-dir", tmp, "--require-installer"]),
                    2,
                )

    def test_installer_smoke_skips_non_windows(self) -> None:
        with mock.patch("smoke_desktop_installer.is_windows", return_value=False), mock.patch("builtins.print"):
            self.assertEqual(smoke_desktop_installer.main([]), 0)
            self.assertEqual(smoke_desktop_installer.main(["--require-installer"]), 2)

    def test_packaged_smoke_requires_native_linux_artifact(self) -> None:
        with TemporaryDirectory() as tmp:
            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=False),
                mock.patch("smoke_desktop_packaged.sys.platform", "linux"),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(smoke_desktop_packaged.main(["--release-dir", tmp]), 2)
        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("linux-unpacked", output)

    def test_packaged_smoke_defaults_to_unsigned_dev_release_dir(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(
                smoke_desktop_packaged._selected_release_dir(None),
                smoke_desktop_packaged.DEFAULT_RELEASE_DIR,
            )

        with TemporaryDirectory() as tmp:
            selected = Path(tmp) / "custom-release-dev"
            with mock.patch.dict("os.environ", {"NEXO_DESKTOP_RELEASE_DEV_DIR": str(selected)}, clear=True):
                self.assertEqual(smoke_desktop_packaged._selected_release_dir(None), selected.resolve())

    def test_packaged_smoke_fails_when_unpacked_exe_is_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(smoke_desktop_packaged.main(["--release-dir", tmp]), 2)

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("SMOKE_FAILED", output)
        self.assertIn("Nexo Desktop.exe", output)
        self.assertIn("dist:dir:dev", output)

    def test_packaged_smoke_launches_with_smoke_env_and_waits_for_exit(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            selected_release = release.resolve()
            app_exe = selected_release / "win-unpacked" / "Nexo Desktop.exe"
            app_exe.parent.mkdir(parents=True)
            app_exe.write_text("", encoding="utf-8")

            def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                self.assertEqual(command[0], str(app_exe))
                self.assertEqual(len(command), 2)
                self.assertTrue(command[1].startswith("--user-data-dir="))
                self.assertTrue(Path(command[1].split("=", 1)[1]).is_dir())
                self.assertEqual(kwargs["cwd"], app_exe.parent)
                self.assertEqual(kwargs["timeout"], 7)
                env = kwargs["env"]
                self.assertIsInstance(env, dict)
                self.assertEqual(env["NEXO_DESKTOP_SMOKE"], "1")
                self.assertEqual(env["NEXO_MODEL_PRIVACY_MODE"], "local_first")
                self.assertEqual(env["NEXO_ALLOW_CLOUD_FALLBACK"], "0")
                self.assertEqual(env["NEXO_ASK_BEFORE_CLOUD"], "1")
                profile = Path(command[1].split("=", 1)[1])
                for key in ("APPDATA", "LOCALAPPDATA", "NEXO_DATA_HOME", "NEXO_DATA_DIR", "NEXO_LICENSE_FILE"):
                    self.assertTrue(Path(env[key]).is_relative_to(profile), key)
                return subprocess.CompletedProcess(
                    command, 0, stdout="[nexo-main] DESKTOP_SMOKE_OK: composed", stderr=""
                )

            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("smoke_desktop_packaged.subprocess.run", side_effect=fake_run) as run,
                mock.patch("builtins.print"),
            ):
                self.assertEqual(
                    smoke_desktop_packaged.main(["--release-dir", str(release), "--timeout", "7"]),
                    0,
                )

        run.assert_called_once()

    def test_packaged_smoke_finds_windows_arm64_unpacked_dir(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            arm = release / "win-arm64-unpacked" / "Nexo Desktop.exe"
            arm.parent.mkdir(parents=True)
            arm.write_text("", encoding="utf-8")
            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("smoke_desktop_packaged.platform.machine", return_value="ARM64"),
            ):
                self.assertEqual(smoke_desktop_packaged._app_executable(release), arm)
            # Un unico paquete arm64 tambien se encuentra desde un Python x64 emulado.
            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("smoke_desktop_packaged.platform.machine", return_value="AMD64"),
            ):
                self.assertEqual(smoke_desktop_packaged._app_executable(release), arm)

    def test_packaged_smoke_prefers_host_arch_when_both_windows_dirs_exist(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            for name in ("win-unpacked", "win-arm64-unpacked"):
                exe = release / name / "Nexo Desktop.exe"
                exe.parent.mkdir(parents=True)
                exe.write_text("", encoding="utf-8")
            for machine, expected in (("AMD64", "win-unpacked"), ("ARM64", "win-arm64-unpacked")):
                with (
                    mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                    mock.patch("smoke_desktop_packaged.platform.machine", return_value=machine),
                ):
                    self.assertEqual(
                        smoke_desktop_packaged._app_executable(release),
                        release / expected / "Nexo Desktop.exe",
                    )

    def test_packaged_smoke_rejects_clean_exit_without_composition_marker(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            app_exe = release / "win-unpacked" / "Nexo Desktop.exe"
            app_exe.parent.mkdir(parents=True)
            app_exe.write_text("", encoding="utf-8")

            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch(
                    "smoke_desktop_packaged.subprocess.run",
                    return_value=subprocess.CompletedProcess([str(app_exe)], 0, stdout="ready", stderr=""),
                ),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(smoke_desktop_packaged.main(["--release-dir", str(release)]), 2)

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("without proving sidecar composition", output)

    def test_packaged_smoke_reports_nonzero_exit(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            app_exe = release / "win-unpacked" / "Nexo Desktop.exe"
            app_exe.parent.mkdir(parents=True)
            app_exe.write_text("", encoding="utf-8")
            failed = subprocess.CompletedProcess([str(app_exe)], 9, stdout="boot", stderr="sidecar failed")

            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("smoke_desktop_packaged.subprocess.run", return_value=failed),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(smoke_desktop_packaged.main(["--release-dir", str(release)]), 2)

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("exited 9", output)
        self.assertIn("sidecar failed", output)

    def test_packaged_smoke_reports_timeout(self) -> None:
        with TemporaryDirectory() as tmp:
            release = Path(tmp)
            app_exe = release / "win-unpacked" / "Nexo Desktop.exe"
            app_exe.parent.mkdir(parents=True)
            app_exe.write_text("", encoding="utf-8")
            timeout = subprocess.TimeoutExpired([str(app_exe)], 3, output="boot", stderr="still starting")

            with (
                mock.patch("smoke_desktop_packaged.is_windows", return_value=True),
                mock.patch("smoke_desktop_packaged.subprocess.run", side_effect=timeout),
                mock.patch("builtins.print") as printed,
            ):
                self.assertEqual(
                    smoke_desktop_packaged.main(["--release-dir", str(release), "--timeout", "3"]),
                    2,
                )

        output = "\n".join(" ".join(str(part) for part in call.args) for call in printed.call_args_list)
        self.assertIn("timed out after 3s", output)
        self.assertIn("still starting", output)

    def test_installer_smoke_verifies_installed_app_and_sidecar_before_launch(self) -> None:
        with TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / "smoke-root"
            installer = Path(tmp) / "Nexo Desktop-0.1.0-x64.exe"
            installer.write_text("", encoding="utf-8")
            expected_policy = self._trusted_policy()
            installed_verified = False

            def fake_run(command: list[str], *, timeout: int) -> None:
                del timeout
                if command[0] == str(installer):
                    install_dir = temp_root / "Nexo Desktop"
                    (install_dir / "resources" / "bin").mkdir(parents=True)
                    (install_dir / "Nexo Desktop.exe").write_text("", encoding="utf-8")
                    (install_dir / "resources" / "bin" / "nexo-bridge.exe").write_text("", encoding="utf-8")
                    (install_dir / "Uninstall Nexo Desktop.exe").write_text("", encoding="utf-8")
                else:
                    (temp_root / "Nexo Desktop" / "Nexo Desktop.exe").unlink()

            def fake_assert_paths(
                paths: tuple[Path, ...],
                *,
                policy: desktop_signing.VerificationPolicy | None = None,
            ) -> tuple[desktop_signing.SignatureStatus, ...]:
                nonlocal installed_verified
                self.assertIs(policy, expected_policy)
                names = {path.name for path in paths}
                if "Nexo Desktop.exe" in names:
                    installed_verified = True
                    self.assertEqual(names, {"Nexo Desktop.exe", "nexo-bridge.exe"})
                return tuple(desktop_signing.SignatureStatus(path, "Valid", thumbprint="ABCDEF") for path in paths)

            def fake_launch(_app_exe: Path, *, seconds: float) -> None:
                del seconds
                self.assertTrue(installed_verified)

            with (
                mock.patch("smoke_desktop_installer.VerificationPolicy.from_env", return_value=expected_policy),
                mock.patch("smoke_desktop_installer.assert_paths_signed", side_effect=fake_assert_paths) as signed,
                mock.patch("smoke_desktop_installer.tempfile.mkdtemp", return_value=str(temp_root)),
                mock.patch("smoke_desktop_installer._run", side_effect=fake_run),
                mock.patch("smoke_desktop_installer._launch", side_effect=fake_launch),
            ):
                smoke_desktop_installer._run_smoke(
                    installer,
                    launch_seconds=0.5,
                    install_timeout=1,
                    uninstall_timeout=1,
                )

        self.assertEqual(signed.call_count, 2)

    def _unsigned_fixture(self, root: Path) -> Path:
        import write_desktop_artifact_manifest

        installer = root / "Nexo Desktop-0.1.0-x64.exe"
        installer.write_bytes(b"installer")
        (root / "release-mode.json").write_text(
            json.dumps(
                {
                    "schema": "nexo.desktop_release",
                    "mode": "unsigned-release",
                    "signed": False,
                    "distributable": True,
                }
            ),
            encoding="utf-8",
        )
        for relative in ("Nexo Desktop.exe", "resources/bin/nexo-bridge.exe", "resources/app.asar"):
            path = root / "win-unpacked" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"original")
        write_desktop_artifact_manifest.write_manifest(root, platform_name="windows", architecture="x64")
        return installer

    def test_unsigned_installer_rejects_bad_metadata_hash_and_traversal_before_execution(self) -> None:
        for corrupt in ("installer", "mode", "traversal", "missing-sidecar"):
            with self.subTest(corrupt=corrupt), TemporaryDirectory() as tmp:
                root = Path(tmp)
                installer = self._unsigned_fixture(root)
                manifest_path = root / "artifact-manifest.json"
                if corrupt == "installer":
                    installer.write_bytes(b"tampered")
                elif corrupt == "mode":
                    (root / "release-mode.json").write_text("{}", encoding="utf-8")
                else:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if corrupt == "traversal":
                        manifest["files"].append({"path": "win-unpacked/../escape", "bytes": 0, "sha256": ""})
                    else:
                        manifest["files"] = [e for e in manifest["files"] if not e["path"].endswith("nexo-bridge.exe")]
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with mock.patch("smoke_desktop_installer._run") as run:
                    with self.assertRaises(smoke_desktop_installer.SmokeError):
                        smoke_desktop_installer._run_smoke(
                            installer, launch_seconds=1, install_timeout=1, uninstall_timeout=1, unsigned_release=True
                        )
                    run.assert_not_called()

    def test_unsigned_installed_hashes_and_cleanup_even_on_launch_failure(self) -> None:
        import shutil

        for failure in (None, "sidecar", "asar", "launch"):
            with self.subTest(failure=failure), TemporaryDirectory() as tmp:
                root = Path(tmp)
                installer = self._unsigned_fixture(root)
                temp_root = root / "installed"
                install_dir = temp_root / "Nexo Desktop"
                commands = []

                def fake_run(
                    command: list[str],
                    *,
                    timeout: int,
                    commands=commands,
                    installer=installer,
                    root=root,
                    install_dir=install_dir,
                    failure=failure,
                ) -> None:
                    del timeout
                    commands.append(command)
                    if command[0] == str(installer):
                        shutil.copytree(root / "win-unpacked", install_dir)
                        (install_dir / "Uninstall Nexo Desktop.exe").write_bytes(b"uninstaller")
                        if failure in {"sidecar", "asar"}:
                            relative = "resources/bin/nexo-bridge.exe" if failure == "sidecar" else "resources/app.asar"
                            (install_dir / relative).write_bytes(b"tampered")
                    else:
                        (install_dir / "Nexo Desktop.exe").unlink()

                with (
                    mock.patch("smoke_desktop_installer.tempfile.mkdtemp", return_value=str(temp_root)),
                    mock.patch("smoke_desktop_installer._run", side_effect=fake_run),
                    mock.patch("smoke_desktop_installer.assert_paths_signed") as signed,
                    mock.patch(
                        "smoke_desktop_installer._launch",
                        side_effect=smoke_desktop_installer.PackagedSmokeError("failed")
                        if failure == "launch"
                        else None,
                    ) as launch,
                ):
                    if failure:
                        with self.assertRaises(
                            (smoke_desktop_installer.SmokeError, smoke_desktop_installer.PackagedSmokeError)
                        ):
                            smoke_desktop_installer._run_smoke(
                                installer,
                                launch_seconds=1,
                                install_timeout=1,
                                uninstall_timeout=1,
                                unsigned_release=True,
                            )
                    else:
                        smoke_desktop_installer._run_smoke(
                            installer, launch_seconds=1, install_timeout=1, uninstall_timeout=1, unsigned_release=True
                        )
                    signed.assert_not_called()
                    self.assertEqual(launch.call_count, 0 if failure in {"sidecar", "asar"} else 1)
                self.assertEqual(len(commands), 2)
                self.assertIn("Uninstall", commands[1][0])
                self.assertFalse(temp_root.exists())

    def test_uninstall_must_remove_executable(self) -> None:
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "Nexo Desktop.exe"
            exe.write_bytes(b"still installed")
            with self.assertRaisesRegex(smoke_desktop_installer.SmokeError, "dejo el ejecutable"):
                smoke_desktop_installer._wait_for_uninstall(exe, timeout=0)

    def test_install_failure_preserves_diagnostic_and_cleans_partial_install(self) -> None:
        for partial in (False, True):
            with self.subTest(partial=partial), TemporaryDirectory() as tmp:
                root = Path(tmp)
                installer = self._unsigned_fixture(root)
                temp_root = root / "installed"
                install_dir = temp_root / "Nexo Desktop"

                def fake_run(command, *, timeout, install_dir=install_dir, installer=installer, partial=partial):
                    if command[0] == str(installer):
                        if partial:
                            install_dir.mkdir(parents=True)
                            (install_dir / "Uninstall Nexo Desktop.exe").write_bytes(b"uninstaller")
                        raise smoke_desktop_installer.SmokeError("original installer failure")

                with (
                    mock.patch("smoke_desktop_installer.tempfile.mkdtemp", return_value=str(temp_root)),
                    mock.patch("smoke_desktop_installer._run", side_effect=fake_run) as run,
                    self.assertRaisesRegex(smoke_desktop_installer.SmokeError, "original installer failure"),
                ):
                    smoke_desktop_installer._run_smoke(
                        installer, launch_seconds=1, install_timeout=1, uninstall_timeout=1, unsigned_release=True
                    )
                self.assertEqual(run.call_count, 2 if partial else 1)
                self.assertFalse(temp_root.exists())

    def test_package_scripts_expose_installer_smoke(self) -> None:
        package = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))

        self.assertEqual(package["scripts"]["smoke:installer"], "python ../scripts/smoke_desktop_installer.py")
        self.assertEqual(
            package["scripts"]["smoke:installer:required"],
            "python ../scripts/smoke_desktop_installer.py --require-installer",
        )
        self.assertEqual(package["scripts"]["smoke:packaged"], "python ../scripts/smoke_desktop_packaged.py")
        self.assertEqual(package["scripts"]["smoke:upgrade"], "python ../scripts/smoke_desktop_upgrade.py")

    def test_electron_builder_documents_non_windows_release_policy(self) -> None:
        config = (ROOT / "desktop" / "electron-builder.yml").read_text(encoding="utf-8")

        self.assertIn("Windows is the primary signed/product-gated desktop target", config)
        self.assertIn("Linux packages are portability artifacts", config)

    def test_electron_builder_windows_signing_config_uses_supported_keys(self) -> None:
        config = (ROOT / "desktop" / "electron-builder.yml").read_text(encoding="utf-8")

        self.assertIn("\n  forceCodeSigning: true", config)
        self.assertIn("\n  signAndEditExecutable: true", config)
        self.assertIn("\n  signExecutable: true", config)
        self.assertIn("\n  signtoolOptions:", config)
        self.assertIn("\n    signingHashAlgorithms:", config)
        self.assertIn("\n    rfc3161TimeStampServer: http://timestamp.digicert.com", config)
        self.assertIn("\n    timeStampServer: http://timestamp.digicert.com", config)


if __name__ == "__main__":
    unittest.main()


class AppVersionBuildFlagTests(unittest.TestCase):
    """El flag --app-version permite construir parches QA con version propia para upgrade/rollback."""

    def test_app_version_validator_accepts_semver_and_prerelease(self) -> None:
        self.assertEqual(build_desktop_dist._app_version("0.2.0"), "0.2.0")
        self.assertEqual(build_desktop_dist._app_version(" 1.10.3 "), "1.10.3")
        self.assertEqual(build_desktop_dist._app_version("0.2.0-qa.1"), "0.2.0-qa.1")

    def test_app_version_validator_rejects_garbage(self) -> None:
        for bad in ("", "1.2", "1.2.3.4", "v1.2.3", "latest", "../evil"):
            with self.assertRaises(argparse.ArgumentTypeError):
                build_desktop_dist._app_version(bad)

    def test_builder_config_injects_extra_metadata_version(self) -> None:
        config = build_desktop_dist._builder_config_text(
            require_signed=False, output_dir=Path("/tmp/qa-out"), app_version="0.2.0"
        )
        self.assertIn('\nextraMetadata:\n  version: "0.2.0"\n', config)

    def test_builder_config_without_app_version_keeps_repo_metadata(self) -> None:
        config = build_desktop_dist._builder_config_text(
            require_signed=False, output_dir=Path("/tmp/qa-out"), app_version=None
        )
        self.assertNotIn("extraMetadata:", config)

    def test_signed_config_also_supports_app_version(self) -> None:
        config = build_desktop_dist._builder_config_text(
            require_signed=True, output_dir=Path("/tmp/qa-out"), app_version="0.2.0"
        )
        self.assertIn('\nextraMetadata:\n  version: "0.2.0"\n', config)
        self.assertIn("forceCodeSigning: true", config)

    def test_no_sign_stages_ignore_sentinel_secrets_and_preserve_signed_unpacked(self) -> None:
        with TemporaryDirectory() as tmp:
            out = (Path(tmp) / "release-stage").resolve()
            sentinels = {
                "WIN_CSC_LINK": "__SENTINEL_CSC_LINK__",
                "CSC_LINK": "__SENTINEL_CSC_LINK__",
                "WIN_CSC_KEY_PASSWORD": "__SENTINEL_PWD__",
                "CSC_KEY_PASSWORD": "__SENTINEL_PWD__",
                "NEXO_WIN_CERT_SHA1": "DEADBEEF",
                "NEXO_WIN_CERT_SUBJECT_NAME": "CN=Sentinel",
            }
            captured_configs: list[str] = []
            commands: list[list[str]] = []

            def run_stage1(cmd: list[str]) -> None:
                commands.append(cmd)
                cfg = next((a.split("=", 1)[1] for a in cmd if a.startswith("--config=")), "")
                if cfg:
                    text = Path(cfg).read_text(encoding="utf-8")
                    captured_configs.append(text)
                    out_line = next(line for line in text.splitlines() if line.strip().startswith("output:"))
                    stage_out = Path(json.loads(out_line.split(":", 1)[1].strip()))
                    unpacked = stage_out / "win-unpacked" / "resources" / "bin"
                    unpacked.mkdir(parents=True, exist_ok=True)
                    (stage_out / "win-unpacked" / "Nexo Desktop.exe").write_bytes(b"unsigned-app")
                    (unpacked / "nexo-bridge.exe").write_bytes(b"unsigned-sidecar")

            with (
                mock.patch("build_desktop_dist.generate_brand_assets") as brand,
                mock.patch("build_desktop_dist._run", side_effect=run_stage1),
                mock.patch("build_desktop_dist.is_windows", return_value=True),
                mock.patch("build_desktop_dist.assert_signing_ready") as readiness,
                mock.patch("build_desktop_dist.sign_windows_file") as sign_one,
                mock.patch("build_desktop_dist.sign_windows_files") as sign_many,
                mock.patch("build_desktop_dist.assert_release_signed") as assert_signed,
                mock.patch.dict("os.environ", sentinels, clear=True),
            ):
                rc = build_desktop_dist.main(["--require-signed", "--dir", "--no-sign", "--output-dir", str(out)])

            self.assertEqual(rc, 0)
            brand.assert_called_once_with()
            readiness.assert_not_called()
            sign_one.assert_not_called()
            sign_many.assert_not_called()
            assert_signed.assert_not_called()
            self.assertEqual(len(captured_configs), 1)
            self.assertIn("forceCodeSigning: false", captured_configs[0])
            self.assertIn("signExecutable: false", captured_configs[0])
            self.assertNotIn("DEADBEEF", captured_configs[0])
            self.assertNotIn("CN=Sentinel", captured_configs[0])
            self.assertFalse((out / "release-mode.json").exists())

            # Simulamos la firma externa sobre el arbol desempaquetado.
            (out / "win-unpacked" / "Nexo Desktop.exe").write_bytes(b"signed-app-bytes")
            (out / "win-unpacked" / "resources" / "bin" / "nexo-bridge.exe").write_bytes(b"signed-sidecar-bytes")

            prepackaged_cmds: list[list[str]] = []

            def run_stage2(cmd: list[str]) -> None:
                prepackaged_cmds.append(cmd)
                cfg = next((a.split("=", 1)[1] for a in cmd if a.startswith("--config=")), "")
                text = Path(cfg).read_text(encoding="utf-8")
                captured_configs.append(text)
                out_line = next(line for line in text.splitlines() if line.strip().startswith("output:"))
                stage_out = Path(json.loads(out_line.split(":", 1)[1].strip()))
                stage_out.mkdir(parents=True, exist_ok=True)
                (stage_out / "Nexo Desktop-0.1.0-x64.exe").write_bytes(b"installer-unsigned")

            with (
                mock.patch("build_desktop_dist.generate_brand_assets") as brand2,
                mock.patch("build_desktop_dist._run", side_effect=run_stage2),
                mock.patch("build_desktop_dist.is_windows", return_value=True),
                mock.patch("build_desktop_dist.assert_signing_ready") as readiness2,
                mock.patch("build_desktop_dist.sign_windows_files") as sign_many2,
                mock.patch("build_desktop_dist.assert_release_signed") as assert_signed2,
                mock.patch.dict("os.environ", sentinels, clear=True),
            ):
                rc2 = build_desktop_dist.main(
                    ["--require-signed", "--from-prepackaged", "--no-sign", "--output-dir", str(out)]
                )

            self.assertEqual(rc2, 0)
            brand2.assert_not_called()
            readiness2.assert_not_called()
            sign_many2.assert_not_called()
            assert_signed2.assert_not_called()
            self.assertEqual(len(prepackaged_cmds), 1)
            self.assertIn("--prepackaged", prepackaged_cmds[0])
            self.assertIn(str(out / "win-unpacked"), prepackaged_cmds[0])
            self.assertEqual((out / "win-unpacked" / "Nexo Desktop.exe").read_bytes(), b"signed-app-bytes")
            self.assertEqual(
                (out / "win-unpacked" / "resources" / "bin" / "nexo-bridge.exe").read_bytes(),
                b"signed-sidecar-bytes",
            )
            self.assertEqual((out / "Nexo Desktop-0.1.0-x64.exe").read_bytes(), b"installer-unsigned")
            self.assertIn("forceCodeSigning: false", captured_configs[1])

    def test_finalize_signed_verifies_signatures_and_writes_manifest(self) -> None:
        with TemporaryDirectory() as tmp:
            out = (Path(tmp) / "release-final").resolve()
            out.mkdir()
            (out / "Nexo Desktop-0.1.0-x64.exe").write_bytes(b"signed-installer")
            with (
                mock.patch("build_desktop_dist.generate_brand_assets") as brand,
                mock.patch("build_desktop_dist._run") as run,
                mock.patch("build_desktop_dist.is_windows", return_value=True),
                mock.patch("build_desktop_dist.assert_release_signed") as assert_signed,
                mock.patch("build_desktop_dist.sign_windows_files") as sign_many,
                mock.patch.dict("os.environ", {"NEXO_WIN_EXPECTED_PUBLISHER": "CN=Nexo"}, clear=True),
            ):
                rc = build_desktop_dist.main(["--finalize-signed", "--output-dir", str(out)])

            self.assertEqual(rc, 0)
            brand.assert_not_called()
            run.assert_not_called()
            sign_many.assert_not_called()
            assert_signed.assert_called_once_with(out, include_installer=True)
            mode = json.loads((out / "release-mode.json").read_text(encoding="utf-8"))
            self.assertEqual(mode["mode"], "signed")
            self.assertTrue(mode["signed"])
            self.assertTrue((out / "artifact-manifest.json").is_file())

    def test_desktop_signing_installer_only_scopes_installer_and_rejects_conflicts(self) -> None:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "release"
            unpacked = out / "win-unpacked"
            unpacked.mkdir(parents=True)
            (unpacked / "Nexo Desktop.exe").write_bytes(b"app")
            with mock.patch.dict("os.environ", {"NEXO_WIN_EXPECTED_PUBLISHER": "CN=Nexo"}, clear=True):
                with mock.patch("sys.stderr"):
                    with self.assertRaises(SystemExit) as bad_flags:
                        desktop_signing.main(["sign", "--dir", "--installer-only", "--release-dir", str(out)])
                    self.assertNotEqual(bad_flags.exception.code, 0)
                    self.assertEqual(
                        desktop_signing.main(["sign", "--installer-only", "--release-dir", str(out)]),
                        2,
                    )

                installer = out / "Nexo Desktop-0.1.0-x64.exe"
                installer.write_bytes(b"installer")
                signed_status = (desktop_signing.SignatureStatus(installer, "Valid", thumbprint="ABC"),)
                with mock.patch("desktop_signing.sign_windows_files", return_value=signed_status) as sign_files:
                    self.assertEqual(
                        desktop_signing.main(["sign", "--installer-only", "--release-dir", str(out)]),
                        0,
                    )
                sign_files.assert_called_once()
                self.assertEqual(sign_files.call_args.args[0], (installer,))

                with mock.patch("desktop_signing.assert_paths_signed", return_value=signed_status) as verify_paths:
                    self.assertEqual(
                        desktop_signing.main(["verify", "--installer-only", "--release-dir", str(out)]),
                        0,
                    )
                verify_paths.assert_called_once()
                self.assertEqual(verify_paths.call_args.args[0], (installer,))


class UpgradeSmokeHelperTests(unittest.TestCase):
    """Logica pura del smoke de upgrade/rollback: hashes, siembra y versiones por nombre."""

    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_hash_tree_detects_modification_and_loss_but_allows_additions(self) -> None:
        data = self.root / "user-data"
        (data / "projects").mkdir(parents=True)
        (data / "projects" / "p.json").write_bytes(b"{}")
        before = smoke_desktop_upgrade._hash_tree(data)

        (data / "projects" / "p.json").write_bytes(b'{"migrated": true}')
        with self.assertRaises(smoke_desktop_upgrade.SmokeError) as ctx:
            smoke_desktop_upgrade._assert_trees_equal(before, smoke_desktop_upgrade._hash_tree(data), label="datos")
        self.assertIn("modificados", str(ctx.exception))

        fresh = self.root / "user-data-2"
        (fresh / "projects").mkdir(parents=True)
        (fresh / "projects" / "p.json").write_bytes(b"{}")
        snapshot = smoke_desktop_upgrade._hash_tree(fresh)
        (fresh / "extra.log").write_bytes(b"new")
        smoke_desktop_upgrade._assert_trees_equal(snapshot, smoke_desktop_upgrade._hash_tree(fresh), label="datos")

        (fresh / "projects" / "p.json").unlink()
        with self.assertRaises(smoke_desktop_upgrade.SmokeError) as ctx:
            smoke_desktop_upgrade._assert_trees_equal(snapshot, smoke_desktop_upgrade._hash_tree(fresh), label="datos")
        self.assertIn("eliminados", str(ctx.exception))

    def test_seeded_profile_is_stable_until_tampered(self) -> None:
        user_data = self.root / "user-data"
        license_dir = self.root / "license"
        smoke_desktop_upgrade._seed_profile(user_data, license_dir)
        seeded = smoke_desktop_upgrade._seeded_hashes(user_data, license_dir)
        self.assertEqual(len(seeded), 4)
        smoke_desktop_upgrade._assert_seeded_identical(
            seeded, user_data_dir=user_data, license_dir=license_dir, label="estable"
        )
        (user_data / "projects" / "demo" / "project.json").write_bytes(b"tampered")
        with self.assertRaises(smoke_desktop_upgrade.SmokeError):
            smoke_desktop_upgrade._assert_seeded_identical(
                seeded, user_data_dir=user_data, license_dir=license_dir, label="tainted"
            )

    def test_version_from_installer_name(self) -> None:
        parse = smoke_desktop_upgrade._version_from_installer_name
        self.assertEqual(parse(Path("Nexo Desktop-0.1.0-x64.exe")), "0.1.0")
        self.assertEqual(parse(Path("Nexo Desktop-0.2.0-qa.1-x64.exe")), "0.2.0-qa.1")
        self.assertIsNone(parse(Path("setup.exe")))

    def test_resolve_expected_version_prefers_explicit_then_filename_then_fails(self) -> None:
        resolve = smoke_desktop_upgrade._resolve_expected_version
        self.assertEqual(resolve("9.9.9", Path("any.exe"), label="old"), "9.9.9")
        self.assertEqual(resolve(None, Path("Nexo Desktop-0.3.0-x64.exe"), label="new"), "0.3.0")
        with self.assertRaises(smoke_desktop_upgrade.SmokeError):
            resolve(None, Path("setup.exe"), label="old")

    def test_corrupt_installer_keeps_size_and_changes_bytes(self) -> None:
        source = self.root / "setup.exe"
        source.write_bytes(bytes(range(256)) * 64)
        target = self.root / "corrupt.exe"
        smoke_desktop_upgrade._corrupt_installer(source, target)
        self.assertEqual(source.stat().st_size, target.stat().st_size)
        self.assertNotEqual(smoke_desktop_upgrade._sha256_file(source), smoke_desktop_upgrade._sha256_file(target))

    def test_main_rejects_equal_versions_without_touching_installers(self) -> None:
        with TemporaryDirectory() as tmp:
            fake = Path(tmp) / "setup.exe"
            fake.write_bytes(b"x")
            if os.name == "nt":
                self.assertEqual(
                    smoke_desktop_upgrade.main(
                        [
                            "--old-installer",
                            str(fake),
                            "--new-installer",
                            str(fake),
                            "--old-version",
                            "1.0.0",
                            "--new-version",
                            "1.0.0",
                        ]
                    ),
                    2,
                )
            else:
                self.assertEqual(
                    smoke_desktop_upgrade.main(
                        ["--old-installer", str(fake), "--new-installer", str(fake), "--require-windows"]
                    ),
                    2,
                )


@unittest.skipUnless(sys.platform == "win32", "lectura de versiones PE solo en Windows")
class ExeProductVersionTests(unittest.TestCase):
    def test_reads_version_from_real_pe(self) -> None:
        # The Windows system DLL has PE version resources; Notepad is optional.
        binary = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "kernel32.dll"
        self.assertTrue(binary.is_file())
        version = smoke_desktop_upgrade._exe_product_version(binary)
        self.assertTrue(version and version[0].isdigit(), f"version ilegible: {version!r}")

    def test_rejects_file_without_version_resources(self) -> None:
        with TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.txt"
            plain.write_bytes(b"not a pe")
            with self.assertRaises(smoke_desktop_upgrade.SmokeError):
                smoke_desktop_upgrade._exe_product_version(plain)

    def test_version_matches_ignores_windows_padding(self) -> None:
        matches = smoke_desktop_upgrade._version_matches
        self.assertTrue(matches("0.1.0.0", "0.1.0"))
        self.assertTrue(matches("0.2.0.0", "0.2.0"))
        self.assertTrue(matches("0.2.0-qa.1", "0.2.0-qa.1"))
        self.assertFalse(matches("0.2.0.0", "0.1.0"))
        self.assertFalse(matches("0.2.1.0", "0.2.0"))

    def test_assert_no_loss_only_fails_on_deletion(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_bytes(b"1")
            (root / "b.txt").write_bytes(b"2")
            before = smoke_desktop_upgrade._hash_tree(root)
            (root / "a.txt").write_bytes(b"rewritten")  # modificacion: permitida aqui
            (root / "new.txt").write_bytes(b"n")  # adicion: permitida
            smoke_desktop_upgrade._assert_no_loss(before, smoke_desktop_upgrade._hash_tree(root), label="ok")
            (root / "b.txt").unlink()  # eliminacion: perdida de datos
            with self.assertRaises(smoke_desktop_upgrade.SmokeError):
                smoke_desktop_upgrade._assert_no_loss(before, smoke_desktop_upgrade._hash_tree(root), label="taint")

    def test_wait_install_dir_cleared_waits_for_the_uninstaller_that_keeps_deleting(self) -> None:
        with TemporaryDirectory() as tmp:
            install = Path(tmp) / "install"
            (install / "resources").mkdir(parents=True)
            (install / "resources" / "sidecar.bin").write_bytes(b"x")

            def delete_later() -> None:
                time.sleep(0.6)  # el .exe ya no esta; NSIS sigue borrando el arbol
                shutil.rmtree(install)

            worker = threading.Thread(target=delete_later)
            worker.start()
            try:
                leftovers, elapsed = smoke_desktop_upgrade._wait_install_dir_cleared(install, timeout=10)
            finally:
                worker.join()
            self.assertEqual(leftovers, [])
            self.assertGreaterEqual(elapsed, 0.4)
            self.assertEqual(smoke_desktop_upgrade._wait_install_dir_cleared(Path(tmp) / "nunca-existio")[0], [])

    def test_wait_install_dir_cleared_reports_what_stays_after_the_timeout(self) -> None:
        with TemporaryDirectory() as tmp:
            install = Path(tmp) / "install"
            install.mkdir()
            (install / "locked.dll").write_bytes(b"x")
            leftovers, elapsed = smoke_desktop_upgrade._wait_install_dir_cleared(install, timeout=0.6)
            self.assertEqual(leftovers, ["locked.dll"])
            self.assertGreaterEqual(elapsed, 0.6)

    def test_uninstall_registry_names_returns_set(self) -> None:
        # En Windows no debe lanzar; el diff contra el snapshot es responsabilidad del smoke real.
        self.assertIsInstance(smoke_desktop_upgrade._uninstall_registry_display_names(), set)
