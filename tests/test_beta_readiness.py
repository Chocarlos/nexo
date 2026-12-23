from __future__ import annotations

import importlib.metadata
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from nexo.beta_readiness import (
    FAIL,
    PASS,
    SKIP,
    WARN,
    BetaCheck,
    BetaCheckReport,
    DemoReport,
    _desktop_check,
    _dict_payload,
    _doctor_check,
    _github_check,
    _http_contract_check,
    _local_model_check,
    _mcp_smoke_check,
    _ollama_optional_check,
    _packaging_check,
    _redaction_check,
    _sandbox_check,
    _string_list,
    _web_docs_check,
    run_beta_check,
    run_demo,
    run_product_check,
)

_DESKTOP_BRAND_FIXTURE_FILES = (
    "assets/brand/nexo-mark.svg",
    "assets/brand/generated/manifest.json",
    "assets/brand/generated/nexo.ico",
    "assets/brand/generated/nexo.icns",
    "assets/brand/generated/nexo.png",
    "assets/brand/generated/linux/512x512.png",
)


def _write_desktop_brand_fixture(desktop: Path) -> None:
    for relative in _DESKTOP_BRAND_FIXTURE_FILES:
        path = desktop / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("brand-fixture", encoding="utf-8")


class BetaReadinessTests(unittest.TestCase):
    def test_beta_check_writes_json_and_markdown(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "beta"
            with mock.patch.dict(
                "os.environ",
                {"NEXO_SANDBOX_PROVIDER": "none", "NEXO_ALLOW_CLOUD_FALLBACK": "0"},
                clear=False,
            ):
                report = run_beta_check(project_root=repo_root, data_dir=out, out_dir=out)
            self.assertTrue(Path(report.json_path).is_file())
            self.assertTrue(Path(report.markdown_path).is_file())
            payload = json.loads(Path(report.json_path).read_text(encoding="utf-8"))
            names = {check["name"] for check in payload["checks"]}
            self.assertIn("web_docs", names)
            self.assertIn("github_connector", names)
            self.assertIn("http_contract", names)
            self.assertIn("desktop", names)

    def test_product_check_writes_product_named_artifacts(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "product"
            with mock.patch.dict(
                "os.environ",
                {"NEXO_SANDBOX_PROVIDER": "none", "NEXO_ALLOW_CLOUD_FALLBACK": "0"},
                clear=False,
            ):
                report = run_product_check(project_root=repo_root, data_dir=out, out_dir=out)
            self.assertTrue(str(report.json_path).endswith("product-check.json"))
            self.assertTrue(str(report.markdown_path).endswith("product-check.md"))
            payload = json.loads(Path(report.json_path).read_text(encoding="utf-8"))
            markdown = Path(report.markdown_path).read_text(encoding="utf-8")

        self.assertEqual(payload["name"], "nexo.product_check")
        self.assertIn("# Nexo Product Check", markdown)

    def test_demo_approve_applies_fixture_patch(self) -> None:
        with TemporaryDirectory() as tmp:
            report = run_demo(project_root=Path(tmp), out_dir=Path(tmp) / "demo", decision="approve")
            root = Path(report.root)
            app = root / "fixture_repo" / "app.py"
            self.assertIn("Nexo demo OK", app.read_text(encoding="utf-8"))
            self.assertTrue(Path(report.report_path).is_file())
            self.assertEqual(report.payload["job"]["status"], "completed")

    def test_demo_reject_keeps_fixture_unchanged(self) -> None:
        with TemporaryDirectory() as tmp:
            report = run_demo(project_root=Path(tmp), out_dir=Path(tmp) / "demo", decision="reject")
            root = Path(report.root)
            app = root / "fixture_repo" / "app.py"
            self.assertNotIn("Nexo demo OK", app.read_text(encoding="utf-8"))
            self.assertEqual(report.payload["job"]["status"], "cancelled")

    def test_report_status_and_strict_exit_codes(self) -> None:
        ok = BetaCheckReport(checks=(BetaCheck("ok", PASS, "ok"),), generated_at="now")
        warn = BetaCheckReport(checks=(BetaCheck("warn", WARN, "warn"),), generated_at="now")
        fail = BetaCheckReport(checks=(BetaCheck("fail", FAIL, "fail"),), generated_at="now")
        optional_warn = BetaCheckReport(
            checks=(BetaCheck("sandbox", WARN, "optional", optional=True),),
            generated_at="now",
        )
        self.assertEqual(ok.status, PASS)
        self.assertEqual(warn.status, WARN)
        self.assertEqual(fail.status, FAIL)
        self.assertEqual(warn.exit_code_for(strict=False), 0)
        self.assertEqual(warn.exit_code_for(strict=True), 1)
        self.assertEqual(optional_warn.exit_code_for(strict=True), 0)
        self.assertEqual(fail.exit_code_for(strict=True), 2)
        self.assertEqual(warn.default_exit_code(), 0)
        self.assertEqual(warn.to_dict()["exit_code"], 0)

        product_warn = BetaCheckReport(
            checks=(BetaCheck("desktop", WARN, "firma pendiente"),),
            generated_at="now",
            report_name="nexo.product_check",
            default_strict=True,
        )
        self.assertEqual(product_warn.default_exit_code(), 1)
        self.assertEqual(product_warn.to_dict()["exit_code"], 1)
        self.assertEqual(product_warn.to_dict()["strict_exit_code"], 1)

    def test_report_markdown_lists_artifacts_when_present(self) -> None:
        report = BetaCheckReport(
            checks=(BetaCheck("x", SKIP, "skip", optional=True),),
            generated_at="now",
            json_path="x.json",
            markdown_path="x.md",
        )
        rendered = report.render_markdown()
        self.assertIn("x.json", rendered)
        self.assertIn("x.md", rendered)

    def test_demo_report_markdown_tolerates_missing_diff(self) -> None:
        report = DemoReport(status="ok", decision="reject", root="r", report_path="r.md", payload={"flow": ["a"]})
        rendered = report.render_markdown()
        self.assertIn("- a", rendered)
        self.assertNotIn("## Diff", rendered)

    def test_demo_rejects_invalid_decision(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                run_demo(project_root=Path(tmp), out_dir=Path(tmp) / "demo", decision="maybe")

    def test_doctor_check_status_mapping(self) -> None:
        class Report:
            def __init__(self, status: str) -> None:
                self.status = status

            def to_dict(self) -> dict[str, object]:
                return {"status": self.status, "summary": {"x": 1}}

        self.assertEqual(_doctor_check(None).status, SKIP)
        self.assertEqual(_doctor_check(Report("OK")).status, PASS)
        self.assertEqual(_doctor_check(Report("WARN")).status, WARN)
        self.assertEqual(_doctor_check(Report("FAIL")).status, FAIL)
        self.assertEqual(_doctor_check(object()).status, WARN)

    def test_local_model_check_fails_on_cloud_or_no_prompt(self) -> None:
        with mock.patch.dict("os.environ", {"NEXO_ALLOW_CLOUD_FALLBACK": "1"}, clear=False):
            self.assertEqual(_local_model_check().status, FAIL)
        with mock.patch.dict(
            "os.environ",
            {"NEXO_ALLOW_CLOUD_FALLBACK": "0", "NEXO_ASK_BEFORE_CLOUD": "0"},
            clear=False,
        ):
            self.assertEqual(_local_model_check().status, FAIL)

    def test_local_model_check_ignores_legacy_cloud_alias(self) -> None:
        # Como nexo/config.py: un alias CHATBOT_* no abre la nube, asi que no hay FAIL falso.
        env = {"CHATBOT_ALLOW_CLOUD_FALLBACK": "1", "CHATBOT_ASK_BEFORE_CLOUD": "0"}
        with mock.patch.dict("os.environ", env, clear=False) as environ:
            for name in ("NEXO_ALLOW_CLOUD_FALLBACK", "NEXO_ASK_BEFORE_CLOUD"):
                environ.pop(name, None)
            self.assertNotEqual(_local_model_check().status, FAIL)

    def test_packaging_check_missing_and_build_warn(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nexo").mkdir()
            (root / "nexo" / "beta_readiness.py").write_text("", encoding="utf-8")
            with mock.patch(
                "nexo.beta_readiness.importlib.metadata.distribution",
                side_effect=importlib.metadata.PackageNotFoundError,
            ):
                self.assertEqual(_packaging_check(root).status, FAIL)
            (root / "pyproject.toml").write_text(
                '[project]\nname = "nexo-agent"\n[project.scripts]\nother = "x:y"\n',
                encoding="utf-8",
            )
            self.assertEqual(_packaging_check(root).status, FAIL)
            (root / "pyproject.toml").write_text(
                "[project]\n"
                'name = "nexo-agent"\n'
                "[project.scripts]\n"
                'nexo = "nexo.cli:main"\n'
                "[tool.setuptools.package-data]\n"
                'nexo = ["license_public_keys.json", "defaults/*.yaml"]\n',
                encoding="utf-8",
            )
            check = _packaging_check(root)
            self.assertEqual(check.status, FAIL)
            self.assertIn("nexo/defaults/models.yaml", check.detail)
            for rel in (
                "nexo/defaults/models.yaml",
                "nexo/defaults/risk_policy.default.yaml",
                "nexo/license_public_keys.json",
            ):
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            with mock.patch("nexo.beta_readiness.importlib.util.find_spec", return_value=None):
                check = _packaging_check(root)
            self.assertEqual(check.status, WARN)
            self.assertIn("wheel cubierto por gate build/test", check.message)
            self.assertTrue(check.optional)
            with mock.patch("nexo.beta_readiness.importlib.util.find_spec", return_value=object()):
                check = _packaging_check(root)
            self.assertEqual(check.status, PASS)
            self.assertIn("metadata/defaults fuente OK", check.message)

    def test_packaging_check_source_requires_package_data_metadata(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nexo").mkdir()
            (root / "nexo" / "beta_readiness.py").write_text("", encoding="utf-8")
            for rel in (
                "nexo/defaults/models.yaml",
                "nexo/defaults/risk_policy.default.yaml",
                "nexo/license_public_keys.json",
            ):
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            (root / "pyproject.toml").write_text(
                "[project]\n"
                'name = "nexo-agent"\n'
                "[project.scripts]\n"
                'nexo = "nexo.cli:main"\n'
                "[tool.setuptools.package-data]\n"
                'nexo = ["license_public_keys.json"]\n',
                encoding="utf-8",
            )

            with mock.patch("nexo.beta_readiness.importlib.util.find_spec", return_value=object()):
                check = _packaging_check(root)

        self.assertEqual(check.status, FAIL)
        self.assertIn("package data no declarado", check.message)
        self.assertIn("nexo/defaults/models.yaml", check.detail)
        self.assertIn("nexo/defaults/risk_policy.default.yaml", check.detail)

    def test_packaging_check_foreign_pyproject_uses_installed_metadata(self) -> None:
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "pyproject.toml").write_text(
                '[project]\nname = "user-project"\n[project.scripts]\nother = "x:y"\n',
                encoding="utf-8",
            )
            installed = BetaCheck("packaging", PASS, "installed")
            with mock.patch("nexo.beta_readiness._installed_packaging_check", return_value=installed) as check:
                result = _packaging_check(workspace)

        self.assertEqual(result, installed)
        check.assert_called_once_with()

    def test_product_check_uses_nexo_root_not_workspace_pyproject(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "user-project"
            out = Path(tmp) / "out"
            workspace.mkdir()
            (workspace / "pyproject.toml").write_text(
                '[project]\nname = "not-nexo"\n[project.scripts]\nother = "x:y"\n',
                encoding="utf-8",
            )
            with (
                mock.patch("nexo.beta_readiness._doctor_check", return_value=BetaCheck("doctor", PASS, "ok")),
                mock.patch(
                    "nexo.beta_readiness._http_contract_check",
                    return_value=BetaCheck("http_contract", PASS, "ok"),
                ),
                mock.patch("nexo.beta_readiness._sandbox_check", return_value=BetaCheck("sandbox", PASS, "ok")),
                mock.patch(
                    "nexo.beta_readiness._local_model_check",
                    return_value=BetaCheck("local_model_config", PASS, "ok"),
                ),
                mock.patch("nexo.beta_readiness._mcp_smoke_check", return_value=BetaCheck("mcp_smoke", PASS, "ok")),
                mock.patch("nexo.beta_readiness._redaction_check", return_value=BetaCheck("redaction", PASS, "ok")),
                mock.patch("nexo.beta_readiness._web_docs_check", return_value=BetaCheck("web_docs", PASS, "ok")),
                mock.patch(
                    "nexo.beta_readiness._github_check",
                    return_value=BetaCheck("github_connector", PASS, "ok"),
                ),
                mock.patch("nexo.beta_readiness._desktop_check", return_value=BetaCheck("desktop", PASS, "ok")),
                mock.patch("nexo.beta_readiness._ollama_optional_check", return_value=BetaCheck("ollama", PASS, "ok")),
                mock.patch("nexo.beta_readiness.importlib.util.find_spec", return_value=object()),
            ):
                report = run_product_check(project_root=workspace, data_dir=out, out_dir=out, nexo_root=repo_root)

        packaging = next(check for check in report.checks if check.name == "packaging")
        self.assertNotEqual(packaging.message, "entrypoint nexo no declarado")
        self.assertEqual(packaging.status, PASS)

    def test_desktop_check_warns_when_source_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            check = _desktop_check(Path(tmp))
        self.assertEqual(check.status, WARN)
        self.assertFalse(check.optional)
        self.assertIn("no verificado", check.message)

    def test_desktop_check_requires_expected_files_and_sidecar_binary(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desktop = root / "desktop"
            (root / "scripts").mkdir()
            _write_desktop_brand_fixture(desktop)
            for script in (
                "build_desktop_dist.py",
                "build_desktop_sidecar.py",
                "desktop_signing.py",
                "generate_desktop_brand.py",
            ):
                content = (
                    "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets"
                    if script == "build_desktop_dist.py"
                    else ""
                )
                (root / "scripts" / script).write_text(content, encoding="utf-8")
            (desktop / "src" / "main").mkdir(parents=True)
            (desktop / "src" / "preload").mkdir(parents=True)
            (desktop / "src" / "renderer" / "screens").mkdir(parents=True)
            for rel in (
                "package.json",
                "package-lock.json",
                "electron-builder.yml",
                "src/main/main.ts",
                "src/main/sidecar.ts",
                "src/main/spawnConfig.ts",
                "src/preload/preload.ts",
                "src/renderer/App.tsx",
                "src/renderer/screens/DiagnosticsScreen.tsx",
            ):
                (desktop / rel).write_text("{}", encoding="utf-8")
            (desktop / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "build:sidecar": "python ../scripts/build_desktop_sidecar.py",
                            "brand:generate": "python ../scripts/generate_desktop_brand.py",
                            "dist": "python ../scripts/build_desktop_dist.py --require-signed",
                            "dist:dir": "python ../scripts/build_desktop_dist.py --dir --require-signed",
                            "dist:dev": "python ../scripts/build_desktop_dist.py --unsigned-dev",
                            "dist:dir:dev": "python ../scripts/build_desktop_dist.py --dir --unsigned-dev",
                            "signing:readiness": "python ../scripts/desktop_signing.py readiness",
                            "verify:signatures": "python ../scripts/desktop_signing.py verify",
                            "verify:signatures:dir": "python ../scripts/desktop_signing.py verify --dir",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (desktop / "electron-builder.yml").write_text(
                "directories:\n"
                "  buildResources: assets/brand/generated\n"
                "mac:\n"
                "  icon: nexo.icns\n"
                "linux:\n"
                "  icon: linux\n"
                "win:\n"
                "  icon: nexo.ico\n"
                "  forceCodeSigning: true\n"
                "  signAndEditExecutable: true\n"
                "  signExts:\n"
                "    - .exe\n"
                "    - .dll\n"
                "    - .node\n"
                "  signingHashAlgorithms:\n"
                "    - sha256\n"
                "  rfc3161TimeStampServer: http://timestamp.digicert.com\n",
                encoding="utf-8",
            )

            check = _desktop_check(root)
            self.assertEqual(check.status, WARN)

            canonical_icon = desktop / "assets" / "brand" / "generated" / "nexo.ico"
            canonical_icon.unlink()
            missing_brand = _desktop_check(root)
            self.assertEqual(missing_brand.status, FAIL)
            self.assertIn("assets/brand/generated/nexo.ico", missing_brand.detail)
            canonical_icon.write_text("brand-fixture", encoding="utf-8")

            platform_dir = "win" if sys.platform.startswith("win") else "mac" if sys.platform == "darwin" else "linux"
            binary_name = "nexo-bridge.exe" if sys.platform.startswith("win") else "nexo-bridge"
            binary = desktop / "resources" / "bin" / platform_dir / binary_name
            binary.parent.mkdir(parents=True)
            binary.write_text("stub", encoding="utf-8")
            check = _desktop_check(root)
            if sys.platform.startswith("win"):
                self.assertEqual(check.status, WARN)
                self.assertIn("release firmado", check.message)
            else:
                self.assertEqual(check.status, PASS)

    def test_desktop_check_includes_signing_readiness_when_windows_release_is_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desktop = root / "desktop"
            (root / "scripts").mkdir()
            _write_desktop_brand_fixture(desktop)
            for script in (
                "build_desktop_dist.py",
                "build_desktop_sidecar.py",
                "desktop_signing.py",
                "generate_desktop_brand.py",
            ):
                content = (
                    "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets"
                    if script == "build_desktop_dist.py"
                    else ""
                )
                (root / "scripts" / script).write_text(content, encoding="utf-8")
            for rel in (
                "src/main/main.ts",
                "src/main/sidecar.ts",
                "src/main/spawnConfig.ts",
                "src/preload/preload.ts",
                "src/renderer/App.tsx",
                "src/renderer/screens/DiagnosticsScreen.tsx",
            ):
                path = desktop / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            (desktop / "package-lock.json").write_text("{}", encoding="utf-8")
            (desktop / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "build:sidecar": "python ../scripts/build_desktop_sidecar.py",
                            "brand:generate": "python ../scripts/generate_desktop_brand.py",
                            "dist": "python ../scripts/build_desktop_dist.py --require-signed",
                            "dist:dir": "python ../scripts/build_desktop_dist.py --dir --require-signed",
                            "dist:dev": "python ../scripts/build_desktop_dist.py --unsigned-dev",
                            "dist:dir:dev": "python ../scripts/build_desktop_dist.py --dir --unsigned-dev",
                            "signing:readiness": "python ../scripts/desktop_signing.py readiness",
                            "verify:signatures": "python ../scripts/desktop_signing.py verify",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (desktop / "electron-builder.yml").write_text(
                "directories:\n"
                "  buildResources: assets/brand/generated\n"
                "mac:\n"
                "  icon: nexo.icns\n"
                "linux:\n"
                "  icon: linux\n"
                "win:\n"
                "  icon: nexo.ico\n"
                "  forceCodeSigning: true\n"
                "  signAndEditExecutable: true\n"
                "  signExts:\n"
                "    - .exe\n"
                "    - .dll\n"
                "    - .node\n"
                "  signingHashAlgorithms:\n"
                "    - sha256\n"
                "  rfc3161TimeStampServer: http://timestamp.digicert.com\n",
                encoding="utf-8",
            )
            sidecar = desktop / "resources" / "bin" / "win" / "nexo-bridge.exe"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text("stub", encoding="utf-8")
            completed = subprocess.CompletedProcess(args=[], returncode=2, stdout="SigningIdentityMissing", stderr="")

            with (
                mock.patch("nexo.beta_readiness.sys.platform", "win32"),
                mock.patch("nexo.beta_readiness.subprocess.run", return_value=completed) as run,
            ):
                check = _desktop_check(root)

        self.assertEqual(check.status, WARN)
        self.assertIn("release firmado", check.message)
        self.assertIn("signing readiness no listo", check.detail)
        self.assertIn("SigningIdentityMissing", check.detail)
        self.assertEqual(run.call_args.args[0][2], "readiness")

    def test_desktop_check_fails_unsigned_windows_release(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desktop = root / "desktop"
            (root / "scripts").mkdir()
            _write_desktop_brand_fixture(desktop)
            for script in (
                "build_desktop_dist.py",
                "build_desktop_sidecar.py",
                "desktop_signing.py",
                "generate_desktop_brand.py",
            ):
                content = (
                    "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets"
                    if script == "build_desktop_dist.py"
                    else ""
                )
                (root / "scripts" / script).write_text(content, encoding="utf-8")
            for rel in (
                "src/main/main.ts",
                "src/main/sidecar.ts",
                "src/main/spawnConfig.ts",
                "src/preload/preload.ts",
                "src/renderer/App.tsx",
                "src/renderer/screens/DiagnosticsScreen.tsx",
            ):
                path = desktop / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            (desktop / "package-lock.json").write_text("{}", encoding="utf-8")
            (desktop / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "build:sidecar": "python ../scripts/build_desktop_sidecar.py",
                            "brand:generate": "python ../scripts/generate_desktop_brand.py",
                            "dist": "python ../scripts/build_desktop_dist.py --require-signed",
                            "dist:dir": "python ../scripts/build_desktop_dist.py --dir --require-signed",
                            "dist:dev": "python ../scripts/build_desktop_dist.py --unsigned-dev",
                            "dist:dir:dev": "python ../scripts/build_desktop_dist.py --dir --unsigned-dev",
                            "signing:readiness": "python ../scripts/desktop_signing.py readiness",
                            "verify:signatures": "python ../scripts/desktop_signing.py verify",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (desktop / "electron-builder.yml").write_text(
                "directories:\n"
                "  buildResources: assets/brand/generated\n"
                "mac:\n"
                "  icon: nexo.icns\n"
                "linux:\n"
                "  icon: linux\n"
                "win:\n"
                "  icon: nexo.ico\n"
                "  forceCodeSigning: true\n"
                "  signAndEditExecutable: true\n"
                "  signExts:\n"
                "    - .exe\n"
                "    - .dll\n"
                "    - .node\n"
                "  signingHashAlgorithms:\n"
                "    - sha256\n"
                "  rfc3161TimeStampServer: http://timestamp.digicert.com\n",
                encoding="utf-8",
            )
            sidecar = desktop / "resources" / "bin" / "win" / "nexo-bridge.exe"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text("stub", encoding="utf-8")
            (desktop / "release" / "win-unpacked").mkdir(parents=True)
            completed = subprocess.CompletedProcess(args=[], returncode=2, stdout="", stderr="NotSigned")

            with (
                mock.patch("nexo.beta_readiness.sys.platform", "win32"),
                mock.patch("nexo.beta_readiness.subprocess.run", return_value=completed),
            ):
                check = _desktop_check(root)

        self.assertEqual(check.status, FAIL)
        self.assertIn("NotSigned", check.detail)

    def test_desktop_check_requires_current_signing_gate_keys(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desktop = root / "desktop"
            (root / "scripts").mkdir()
            _write_desktop_brand_fixture(desktop)
            for script in (
                "build_desktop_dist.py",
                "build_desktop_sidecar.py",
                "desktop_signing.py",
                "generate_desktop_brand.py",
            ):
                content = (
                    "release-dev release_artifacts sign_windows_files assert_signing_ready generate_brand_assets"
                    if script == "build_desktop_dist.py"
                    else ""
                )
                (root / "scripts" / script).write_text(content, encoding="utf-8")
            for rel in (
                "package-lock.json",
                "src/main/main.ts",
                "src/main/sidecar.ts",
                "src/main/spawnConfig.ts",
                "src/preload/preload.ts",
                "src/renderer/App.tsx",
                "src/renderer/screens/DiagnosticsScreen.tsx",
            ):
                path = desktop / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            (desktop / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "build:sidecar": "python ../scripts/build_desktop_sidecar.py",
                            "brand:generate": "python ../scripts/generate_desktop_brand.py",
                            "dist": "python ../scripts/build_desktop_dist.py --require-signed",
                            "dist:dir": "python ../scripts/build_desktop_dist.py --dir --require-signed",
                            "dist:dev": "python ../scripts/build_desktop_dist.py --unsigned-dev",
                            "dist:dir:dev": "python ../scripts/build_desktop_dist.py --dir --unsigned-dev",
                            "signing:readiness": "python ../scripts/desktop_signing.py readiness",
                            "verify:signatures": "python ../scripts/desktop_signing.py verify",
                        }
                    }
                ),
                encoding="utf-8",
            )
            (desktop / "electron-builder.yml").write_text(
                "directories:\n"
                "  buildResources: assets/brand/generated\n"
                "mac:\n"
                "  icon: nexo.icns\n"
                "linux:\n"
                "  icon: linux\n"
                "win:\n"
                "  icon: nexo.ico\n"
                "  forceCodeSigning: false\n"
                "  signAndEditExecutable: true\n"
                "  signExts:\n"
                "    - .exe\n"
                "    - .dll\n"
                "    - .node\n"
                "  signingHashAlgorithms:\n"
                "    - sha256\n"
                "  rfc3161TimeStampServer: http://timestamp.digicert.com\n",
                encoding="utf-8",
            )

            check = _desktop_check(root)

        self.assertEqual(check.status, FAIL)
        self.assertIn("forceCodeSigning", check.detail or check.message)

    def test_packaging_check_installed_distribution(self) -> None:
        class EntryPoint:
            group = "console_scripts"
            name = "nexo"
            value = "nexo.cli:main"

        class Distribution:
            version = "0.1.0"
            entry_points = (EntryPoint(),)
            files = (
                "nexo/cli.py",
                "nexo/defaults/models.yaml",
                "nexo/defaults/risk_policy.default.yaml",
                "nexo/license_public_keys.json",
            )

        with TemporaryDirectory() as tmp:
            with (
                mock.patch("nexo.beta_readiness._running_from_source_tree", return_value=False),
                mock.patch("nexo.beta_readiness.importlib.metadata.distribution", return_value=Distribution()),
            ):
                check = _packaging_check(Path(tmp))

        self.assertEqual(check.status, PASS)
        self.assertIn("defaults OK", check.message)

    def test_packaging_check_installed_distribution_requires_defaults(self) -> None:
        class EntryPoint:
            group = "console_scripts"
            name = "nexo"
            value = "main:main"

        class Distribution:
            version = "0.1.0"
            entry_points = (EntryPoint(),)
            files = ("nexo/cli.py", "nexo/license_public_keys.json")

        with TemporaryDirectory() as tmp:
            with (
                mock.patch("nexo.beta_readiness._running_from_source_tree", return_value=False),
                mock.patch("nexo.beta_readiness.importlib.metadata.distribution", return_value=Distribution()),
            ):
                check = _packaging_check(Path(tmp))

        self.assertEqual(check.status, FAIL)
        self.assertIn("models.yaml", check.detail)

    def test_ollama_smoke_skips_when_cli_missing(self) -> None:
        with mock.patch("nexo.beta_readiness.shutil.which", return_value=None):
            check = _ollama_optional_check()
        self.assertEqual(check.status, SKIP)
        self.assertTrue(check.optional)

    def test_http_contract_missing_domain_fails(self) -> None:
        with mock.patch("nexo.beta_readiness.HTTP_STABLE_ENDPOINTS", ({"domain": "runtime"},)):
            check = _http_contract_check()
        self.assertEqual(check.status, FAIL)

    def test_sandbox_check_passes_when_container_can_execute(self) -> None:
        class Iso:
            can_execute_untrusted = True

            def to_dict(self) -> dict[str, object]:
                return {"kind": "container"}

        with mock.patch("nexo.beta_readiness.ExecutionIsolation.detect", return_value=Iso()):
            self.assertEqual(_sandbox_check().status, PASS)

    def test_mcp_smoke_failure_branches(self) -> None:
        class BadDisabled:
            def __init__(self, **kwargs) -> None:
                self.enabled = kwargs.get("enabled")

            def call_tool(self, name: str):
                return type("Result", (), {"status": "ok"})()

            def list_tools(self):
                return ()

        class BadEnabled(BadDisabled):
            def call_tool(self, name: str):
                return type("Result", (), {"status": "disabled"})()

            def list_tools(self):
                return ("tool",)

        with mock.patch("nexo.beta_readiness.McpAdapter", BadDisabled):
            self.assertEqual(_mcp_smoke_check().status, FAIL)
        with mock.patch("nexo.beta_readiness.McpAdapter", BadEnabled):
            self.assertEqual(_mcp_smoke_check().status, FAIL)

    def test_redaction_check_failure_branches(self) -> None:
        with mock.patch("nexo.beta_readiness.redact_sensitive_text", side_effect=lambda text: str(text)):
            self.assertEqual(_redaction_check().status, FAIL)
        with (
            mock.patch("nexo.beta_readiness.redact_sensitive_text", return_value="token=[REDACTED]"),
            mock.patch("nexo.beta_readiness.contains_secret", return_value=False),
        ):
            self.assertEqual(_redaction_check().status, FAIL)

    def test_web_docs_failure_branches(self) -> None:
        class Result:
            def __init__(self, status: str, ok: bool = False, audit: bool = False, citations=()) -> None:
                self.status = status
                self.ok = ok
                self.audit_logged = audit
                self.citations = citations

            def to_dict(self) -> dict[str, object]:
                return {"redacted_summary": "ok"}

        class BadApprovalRunner:
            def __init__(self, **kwargs) -> None:
                self.calls = 0

            def run(self, *args, **kwargs):
                self.calls += 1
                return Result("blocked") if self.calls == 1 else Result("ok", True, True, ("u",))

        class BadAuditRunner(BadApprovalRunner):
            def run(self, *args, **kwargs):
                self.calls += 1
                return Result("needs_approval") if self.calls == 1 else Result("ok", True, False, ())

        class SecretRunner(BadApprovalRunner):
            def run(self, *args, **kwargs):
                self.calls += 1
                res = Result("needs_approval") if self.calls == 1 else Result("ok", True, True, ("u",))
                res.to_dict = lambda: {"redacted_summary": "ghp_secret"}
                return res

        with TemporaryDirectory() as tmp:
            with mock.patch("nexo.beta_readiness.WebToolRunner", BadApprovalRunner):
                self.assertEqual(_web_docs_check(data_dir=Path(tmp)).status, FAIL)
            with mock.patch("nexo.beta_readiness.WebToolRunner", BadAuditRunner):
                self.assertEqual(_web_docs_check(data_dir=Path(tmp)).status, FAIL)
            with mock.patch("nexo.beta_readiness.WebToolRunner", SecretRunner):
                self.assertEqual(_web_docs_check(data_dir=Path(tmp)).status, FAIL)

    def test_github_check_detects_inconsistent_smoke(self) -> None:
        class BadDispatcher:
            def __init__(self, provider) -> None:
                pass

            def read_context_item(self, resource_path: str, *, approved: bool):
                if not approved:
                    return type("Item", (), {"trust_level": "external"})()
                return type("Item", (), {"trust_level": "workspace"})()

            def create_pull_request(self, draft, *, approved: bool):
                return {"status": "created"}

        with mock.patch("nexo.beta_readiness.GitWorkflowDispatcher", BadDispatcher):
            self.assertEqual(_github_check().status, FAIL)

    def test_small_payload_helpers(self) -> None:
        self.assertEqual(_dict_payload({"a": 1}), {"a": 1})
        self.assertEqual(_dict_payload("x"), {})
        self.assertEqual(_string_list(("a", 2)), ["a", "2"])
        self.assertEqual(_string_list("not-list"), [])

    def tearDown(self) -> None:
        repo_tmp = Path(__file__).resolve().parents[1] / ".test_tmp" / "beta-check"
        shutil.rmtree(repo_tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
