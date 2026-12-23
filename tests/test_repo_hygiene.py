from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# NX-23: basura conocida que NUNCA debe rastrearse en el repo. Son artefactos de
# sesion/demo/CI (regeneran localmente) que ya viven en .gitignore. El gate
# compara por TRACKING (git ls-files), nunca por bytes del fichero, para no
# depender de CRLF/LF ni de la presencia fisica del artefacto en el working tree.
KNOWN_JUNK = (
    "example.py",
    "pasted.txt",
    "context_pack.md",
    "coverage.json",
    ".coverage",
    "user_models.yaml",
)

# Patrones que jamas deben aparecer en un fichero rastreado.
JUNK_PATH_PATTERNS = (
    re.compile(r"\.pyc$"),
    re.compile(r"(^|/)__pycache__/"),
    re.compile(r"\.egg-info/"),
    re.compile(r"^build/"),
    re.compile(r"^[^/]+\.log$"),  # logs sueltos en la raiz
    re.compile(r"^\.coverage"),
)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


@unittest.skipUnless(
    shutil.which("git") is not None and (ROOT / ".git").exists(),
    "requiere un checkout git (no aplica a sdist extraido)",
)
class RepoHygieneTests(unittest.TestCase):
    """Gate fail-closed que impide re-ensuciar la raiz del repo (NX-23)."""

    @classmethod
    def setUpClass(cls) -> None:
        result = _git("ls-files")
        assert result.returncode == 0, f"git ls-files fallo: {result.stderr}"
        cls.tracked = tuple(line for line in result.stdout.splitlines() if line)

    def test_known_junk_is_not_tracked(self) -> None:
        tracked_set = set(self.tracked)
        for name in KNOWN_JUNK:
            self.assertNotIn(
                name,
                tracked_set,
                f"'{name}' esta rastreado en git; es basura de sesion/CI y debe seguir ignorado",
            )

    def test_no_tracked_file_matches_junk_pattern(self) -> None:
        offenders = [path for path in self.tracked if any(pattern.search(path) for pattern in JUNK_PATH_PATTERNS)]
        self.assertEqual(
            offenders,
            [],
            f"ficheros rastreados que matchean patrones de basura: {offenders}",
        )

    def test_known_junk_stays_gitignored(self) -> None:
        # Refuerzo fail-closed: cada entrada debe seguir ignorada, de modo que un
        # `git add` accidental (sin -f) no la incluya. check-ignore -q -> 0 si
        # esta ignorada.
        for name in KNOWN_JUNK:
            result = _git("check-ignore", "-q", name)
            self.assertEqual(
                result.returncode,
                0,
                f"'{name}' ya no esta en .gitignore; podria colarse a un commit",
            )


if __name__ == "__main__":
    unittest.main()
