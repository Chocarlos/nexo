"""NEXO-2a4.36: --unsigned-release valida el --output-dir antes de construir nada.

Aislamiento: las constantes de rutas del script (repo, desktop/, release*) apuntan a un
arbol falso dentro de un directorio temporal, y en los casos de rechazo cualquier
escritura de artefactos dispara un tripwire. Si la validacion regresa, el test falla
sin escribir release-mode.json, manifiestos ni SHA256SUMS en el repo real.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_desktop_dist  # noqa: E402

REAL_REPO_ROOT = build_desktop_dist.REPO_ROOT


def _write_mode(directory: Path, mode: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "release-mode.json").write_text(json.dumps({"schema": "nexo.desktop_release", "mode": mode}))
    (directory / "installer.exe").write_bytes(b"x")


def _fake_copy(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "Nexo Desktop-1.0.0-x64.exe").write_bytes(b"installer")


def _tripwire(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("--unsigned-release debio rechazar el --output-dir antes de escribir artefactos")


class UnsignedReleaseOutputDirTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.desktop = self.repo / "desktop"
        self.desktop.mkdir(parents=True)
        (self.repo / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        patcher = mock.patch.multiple(
            build_desktop_dist,
            REPO_ROOT=self.repo,
            DESKTOP_DIR=self.desktop,
            RELEASE_DIR=self.desktop / "release",
            RELEASE_DEV_DIR=self.desktop / "release-dev",
            RELEASE_UNSIGNED_DIR=self.desktop / "release-unsigned",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(build_desktop_dist.RELEASE_DIR_ENV, None)

    def _run_main(self, output_dir: Path, *, expect_reject: bool) -> int:
        with (
            mock.patch("build_desktop_dist.generate_brand_assets") as brand,
            mock.patch("build_desktop_dist._run") as run,
            mock.patch(
                "build_desktop_dist._write_temporary_builder_config",
                return_value=self.tmp / "builder.yml",
            ),
            mock.patch(
                "build_desktop_dist._copy_artifacts",
                side_effect=_tripwire if expect_reject else _fake_copy,
            ),
            mock.patch(
                "build_desktop_dist.write_manifest",
                side_effect=_tripwire if expect_reject else build_desktop_dist.write_manifest,
            ),
        ):
            try:
                code = build_desktop_dist.main(["--unsigned-release", "--output-dir", str(output_dir)])
            except SystemExit as exit_:
                code = int(exit_.code or 0)
            if code == 2:
                run.assert_not_called()
                brand.assert_not_called()
            return code

    def test_rejects_dir_holding_signed_release(self) -> None:
        target = self.tmp / "out"
        _write_mode(target, "signed")
        self.assertEqual(self._run_main(target, expect_reject=True), 2)

    def test_rejects_dir_with_foreign_files(self) -> None:
        target = self.tmp / "out"
        target.mkdir()
        (target / "notas.txt").write_text("mias")
        self.assertEqual(self._run_main(target, expect_reject=True), 2)

    def test_rejects_canonical_and_env_signed_release_dirs(self) -> None:
        self.assertEqual(self._run_main(build_desktop_dist.RELEASE_DIR, expect_reject=True), 2)
        env_signed = self.tmp / "signed-elsewhere"
        os.environ[build_desktop_dist.RELEASE_DIR_ENV] = str(env_signed)
        self.assertEqual(self._run_main(env_signed, expect_reject=True), 2)

    def test_rejects_repo_desktop_and_ancestors(self) -> None:
        for target in (self.repo, self.desktop, self.tmp):
            with self.subTest(target=str(target)):
                self.assertEqual(self._run_main(target, expect_reject=True), 2)

    def test_real_repo_paths_are_rejected_without_writing(self) -> None:
        for target in (REAL_REPO_ROOT, REAL_REPO_ROOT / "desktop", REAL_REPO_ROOT.parent):
            with self.subTest(target=str(target)):
                self.assertEqual(self._run_main(target, expect_reject=True), 2)

    @unittest.skipUnless(os.name == "nt", "rutas insensibles a mayusculas solo en Windows")
    def test_rejects_protected_dirs_with_different_case_on_windows(self) -> None:
        for target in (str(self.desktop).upper(), str(self.repo).lower()):
            with self.subTest(target=target):
                self.assertEqual(self._run_main(Path(target), expect_reject=True), 2)

    def test_rejects_symlink_to_protected_dir(self) -> None:
        link = self.tmp / "alias-del-repo"
        try:
            link.symlink_to(self.repo, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"no se pueden crear symlinks aqui: {exc}")
        self.assertEqual(self._run_main(link, expect_reject=True), 2)

    def test_accepts_new_empty_or_previous_unsigned_release_dir(self) -> None:
        fresh = self.tmp / "fresh"
        empty = self.tmp / "empty"
        empty.mkdir()
        previous = self.tmp / "previous"
        _write_mode(previous, "unsigned-release")
        for target in (fresh, empty, previous):
            with self.subTest(target=target.name):
                self.assertEqual(self._run_main(target, expect_reject=False), 0)
                self.assertTrue((target / "SHA256SUMS.txt").is_file())


if __name__ == "__main__":
    unittest.main()
