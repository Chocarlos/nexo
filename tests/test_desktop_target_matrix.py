from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import yaml

from scripts.check_desktop_matrix import github_matrix, main, manual_target_for_phase, validate_matrix
from scripts.write_desktop_artifact_manifest import main as manifest_main
from scripts.write_desktop_artifact_manifest import prepare_qa_upload, write_manifest


class DesktopTargetMatrixTests(unittest.TestCase):
    def test_matrix_covers_native_six_target_contract(self) -> None:
        targets = validate_matrix()
        self.assertEqual(len(targets), 6)
        self.assertEqual(
            {item["runner"] for item in targets},
            {"windows-latest", "windows-11-arm", "macos-15-intel", "macos-latest", "ubuntu-latest", "ubuntu-24.04-arm"},
        )

    def test_macos_x64_is_the_only_manual_ci_target(self) -> None:
        targets = validate_matrix()
        self.assertEqual({item["id"] for item in targets if item["ci"] == "manual"}, {"macos-x64"})

    def test_github_matrix_runs_push_targets_and_macos_x64_only_on_demand(self) -> None:
        targets = validate_matrix()
        push = github_matrix(targets)["include"]
        self.assertEqual(
            [item["target"] for item in push],
            ["windows-x64", "windows-arm64", "macos-arm64", "linux-x64", "linux-arm64"],
        )
        self.assertEqual(
            push[1],
            {"target": "windows-arm64", "os": "windows-11-arm", "platform": "windows", "architecture": "arm64"},
        )
        manual = github_matrix(targets, manual_target="macos-x64")["include"]
        self.assertEqual(
            manual, [{"target": "macos-x64", "os": "macos-15-intel", "platform": "macos", "architecture": "x64"}]
        )
        with self.assertRaises(ValueError):
            github_matrix(targets, manual_target="linux-x64")

    def test_workflow_phase_selects_manual_target(self) -> None:
        self.assertIsNone(manual_target_for_phase(""))
        self.assertIsNone(manual_target_for_phase("desktop"))
        self.assertIsNone(manual_target_for_phase("all"))
        self.assertIsNone(manual_target_for_phase("desktop-signed"))
        self.assertEqual(manual_target_for_phase("desktop-macos-x64"), "macos-x64")

    def test_github_matrix_cli_emits_github_output_line(self) -> None:
        with mock.patch("builtins.print") as printed:
            self.assertEqual(main(["--github-matrix", "desktop-macos-x64"]), 0)
        line = printed.call_args.args[0]
        self.assertTrue(line.startswith("matrix="))
        self.assertEqual(json.loads(line.removeprefix("matrix="))["include"][0]["target"], "macos-x64")

    def test_workflow_desktop_job_uses_generated_matrix_and_manual_phase(self) -> None:
        workflow = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "desktop.yml").read_text(encoding="utf-8")
        )
        options = workflow[True]["workflow_dispatch"]["inputs"]["phase"]["options"]
        self.assertIn("desktop-macos-x64", options)
        desktop = workflow["jobs"]["desktop"]
        self.assertEqual(desktop["needs"], "desktop-matrix")
        self.assertEqual(desktop["strategy"]["matrix"], "${{ fromJSON(needs.desktop-matrix.outputs.matrix) }}")
        self.assertIn("--github-matrix", workflow["jobs"]["desktop-matrix"]["steps"][1]["run"])
        self.assertIn("desktop-macos-x64", workflow["jobs"]["desktop-matrix"]["if"])

    def test_workflow_uploads_staged_packages_after_both_smokes(self) -> None:
        path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "desktop.yml"
        steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["desktop"]["steps"]
        by_name = {step.get("name"): index for index, step in enumerate(steps)}
        prepare = by_name["Prepare unsigned Desktop QA artifacts"]
        upload = by_name["Upload unsigned Desktop QA artifacts"]
        self.assertLess(by_name["Smoke packaged Desktop sidecar (Windows/macOS)"], prepare)
        self.assertLess(by_name["Smoke packaged Desktop sidecar (Linux)"], prepare)
        self.assertLess(prepare, upload)
        self.assertIn("scripts/write_desktop_artifact_manifest.py", steps[prepare]["run"])
        self.assertIn('--release-dir "${{ runner.temp }}/nexo-desktop-release-dev"', steps[prepare]["run"])
        self.assertIn('--qa-upload-dir "${{ runner.temp }}/nexo-desktop-qa-upload"', steps[prepare]["run"])
        self.assertIn('--platform "${{ matrix.platform }}"', steps[prepare]["run"])
        self.assertIn('--architecture "${{ matrix.architecture }}"', steps[prepare]["run"])
        self.assertEqual(steps[upload]["with"]["path"], "${{ runner.temp }}/nexo-desktop-qa-upload/")
        self.assertEqual(steps[upload]["with"]["retention-days"], 7)

    def test_qa_upload_cli_writes_checksums_for_exact_native_payload(self) -> None:
        variants = (
            ("windows", ("Nexo Desktop-1.0-x64.exe",)),
            ("macos", ("Nexo Desktop-1.0-x64.dmg",)),
            ("linux", ("Nexo Desktop-1.0-x64.AppImage", "Nexo Desktop-1.0-x64.deb")),
        )
        for system, package_names in variants:
            with self.subTest(system=system), TemporaryDirectory() as temp:
                source = Path(temp) / "release"
                source.mkdir()
                upload = Path(temp) / "upload"
                names = (*package_names, "release-mode.json")
                for name in names:
                    (source / name).write_bytes(name.encode())
                (source / "builder-debug.yml").write_bytes(b"debug")
                unpacked = source / f"{system}-unpacked"
                unpacked.mkdir()
                (unpacked / "nexo.exe").write_bytes(b"unpacked build")
                full_manifest = write_manifest(source)
                original = full_manifest.read_bytes()

                self.assertEqual(
                    manifest_main(
                        [
                            "--release-dir",
                            str(source),
                            "--qa-upload-dir",
                            str(upload),
                            "--platform",
                            system,
                            "--architecture",
                            "x64",
                        ]
                    ),
                    0,
                )

                self.assertEqual({path.name for path in upload.iterdir()}, {*names, "artifact-manifest.json"})
                self.assertEqual(full_manifest.read_bytes(), original)
                self.assertEqual((unpacked / "nexo.exe").read_bytes(), b"unpacked build")
                manifest = json.loads((upload / "artifact-manifest.json").read_bytes())
                self.assertEqual(manifest["platform"], system)
                self.assertEqual(manifest["architecture"], "x64")
                self.assertEqual(
                    manifest["files"],
                    [
                        {"path": name, "bytes": len(name), "sha256": hashlib.sha256(name.encode()).hexdigest()}
                        for name in sorted(names)
                    ],
                )

    def test_incomplete_qa_build_fails_before_creating_upload_directory(self) -> None:
        with TemporaryDirectory() as temp:
            source, upload = Path(temp) / "release", Path(temp) / "upload"
            source.mkdir()
            (source / "nexo.AppImage").write_bytes(b"artifact")
            (source / "release-mode.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"paquete QA \.deb.*encontrados: 0"):
                prepare_qa_upload(source, upload, platform_name="linux", architecture="x64")
            self.assertFalse(upload.exists())

    def test_qa_staging_preserves_existing_output_and_rolls_back_its_own_files(self) -> None:
        with TemporaryDirectory() as temp:
            source, upload = Path(temp) / "release", Path(temp) / "upload"
            source.mkdir()
            upload.mkdir()
            sentinel = upload / "another-run.txt"
            sentinel.write_text("existing", encoding="utf-8")
            (source / "Nexo Desktop-x64.exe").write_bytes(b"installer")
            (source / "release-mode.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                prepare_qa_upload(source, upload, platform_name="windows", architecture="x64")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing")

            retry = Path(temp) / "retry"
            with mock.patch(
                "scripts.write_desktop_artifact_manifest.write_manifest", side_effect=OSError("write failed")
            ):
                with self.assertRaisesRegex(OSError, "write failed"):
                    prepare_qa_upload(source, retry, platform_name="windows", architecture="x64")
            self.assertFalse(retry.exists())

    def test_artifact_manifest_records_checksums_and_excludes_itself(self) -> None:
        with TemporaryDirectory() as temp:
            release = Path(temp) / "release"
            release.mkdir()
            (release / "Nexo Desktop-x64.zip").write_bytes(b"artifact")
            path = write_manifest(release, platform_name="linux", architecture="x64")
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "nexo.desktop_artifacts")
            self.assertEqual(payload["platform"], "linux")
            self.assertEqual(payload["files"][0]["path"], "Nexo Desktop-x64.zip")
            self.assertNotIn("artifact-manifest.json", {item["path"] for item in payload["files"]})


if __name__ == "__main__":
    unittest.main()
