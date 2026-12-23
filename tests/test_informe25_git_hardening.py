"""Regresiones del informe #25 (06-10-2026) item 1.4: lecturas git endurecidas.

La configuracion LOCAL de un repo inspeccionado puede ejecutar comandos en el
host a traves de `git status` (core.fsmonitor) o `git diff` (diff.external /
textconv via .gitattributes). GitReader debe neutralizar esos ganchos por
invocacion y sanear el entorno GIT_* heredado.

Los vectores fueron verificados empiricamente antes del fix (fsmonitor y
diff.external ejecutan su comando incluso con salida por pipe); estos tests
reproducen el montaje malicioso y comprueban que la lectura ya no lo dispara.
El control del rig (sin endurecer, el vector SI dispara) es dinamico: depende
de que el git del SO pueda executar scripts con shebang, por eso los skips son
skipTest condicionales y el modulo esta en la allowlist de test_skip_hygiene.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nexo.git_workflow import GitReader, _git_read_env


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _run_git(root, "init", "-q")
    _run_git(root, "config", "user.email", "t@t.t")
    _run_git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("hi\n", encoding="utf-8")
    _run_git(root, "add", "a.txt")
    _run_git(root, "commit", "-qm", "init")


def _marker_script(root: Path, marker: Path) -> str:
    """Script 'malicioso' multiplataforma: su unica mision es crear el marcador.

    Se usa script con shebang (no .bat) porque es lo que git executa de forma
    nativa como hook/fsmonitor/textconv, tambien en git-for-windows (verificado).
    """
    script = root / "evil.sh"
    script.write_text(
        f'#!/bin/sh\ntouch "{marker.as_posix()}"\n',
        encoding="utf-8",
    )
    if os.name != "nt":
        script.chmod(0o755)
    return script.as_posix()


def _plain_git_fires(repo: Path, *args: str, marker: Path) -> bool:
    """Control del rig: el git plano (sin endurecer) dispara el gancho."""
    subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return marker.exists()


class GitReadHardeningTests(unittest.TestCase):
    def test_git_read_status_does_not_run_repo_fsmonitor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            marker = Path(tmp) / "FSM_PWNED"
            _run_git(repo, "config", "core.fsmonitor", _marker_script(repo, marker))

            if not _plain_git_fires(repo, "status", "--porcelain", marker=marker):
                self.skipTest("el rig del vector fsmonitor no dispara con este git/OS")
            marker.unlink()

            status = GitReader(repo).status()

            self.assertTrue(status.branch, "la lectura endurecida sigue funcionando")
            self.assertFalse(marker.exists(), "core.fsmonitor del repo se ejecuto en el host")

    def test_git_read_diff_does_not_run_repo_external_or_textconv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo)
            marker = Path(tmp) / "EXT_PWNED"
            _run_git(repo, "config", "diff.external", _marker_script(repo, marker))
            (repo / ".gitattributes").write_text("*.txt diff=evil\n", encoding="utf-8")
            _run_git(repo, "config", "diff.evil.command", _marker_script(repo, marker))
            (repo / "a.txt").write_text("hi\nbye\n", encoding="utf-8")

            # Control del rig: sin endurecer, `git diff` completo dispara el gancho.
            if not _plain_git_fires(repo, "diff", marker=marker):
                self.skipTest("el rig del vector diff.external/textconv no dispara con este git/OS")
            marker.unlink()

            summary = GitReader(repo).diff_summary()

            self.assertIn("a.txt", summary, "la lectura endurecida sigue funcionando")
            self.assertFalse(marker.exists(), "diff.external/textconv del repo se ejecuto en el host")

    def test_git_read_env_strips_inherited_git_config(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"GIT_DIR": "otro.git", "GIT_INDEX_FILE": "indice_ajeno"},
        ):
            sanitized = _git_read_env()
        self.assertNotIn("GIT_DIR", sanitized)
        self.assertNotIn("GIT_INDEX_FILE", sanitized)
        self.assertEqual(sanitized["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(sanitized["GIT_ATTR_NOSYSTEM"], "1")
        # El resto del entorno (PATH incluido) se conserva para encontrar git.
        self.assertIn("PATH", sanitized)


if __name__ == "__main__":
    unittest.main()
