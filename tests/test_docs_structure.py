"""Estructura de la documentacion publica: pares es/en, enlaces y material interno.

La documentacion publica tiene una version en espanol (`X.md`, referencia) y su
par en ingles (`X.en.md`) en la misma carpeta. Estos tests fijan que cada par
exista, lleve el selector de idioma, conserve la misma estructura (encabezados y
bloques de codigo) y que los enlaces relativos resuelvan sin apuntar a material
interno que no se exporta.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Carpetas cuyo Markdown es documentacion publica.
DOC_DIRS = ("docs", "integrations", "desktop/docs")
# Archivos sueltos de documentacion publica.
DOC_FILES = (
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    "desktop/README.md",
    "desktop/src/renderer/perf/README.md",
    "tests/README.md",
    "pruebas-nexo/README.md",
)
# Fuera del alcance bilingue: tooling de agentes y evidencia privada.
EXCLUDED = ("docs/agent-tools.md",)
EXCLUDED_DIRS = ("docs/security/",)

_FENCE = re.compile(r"^(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_LINK = re.compile(r"\]\(([^)\s]+)\)|(?:src|srcset|href)=\"([^\"]+)\"")


def _public_docs() -> list[Path]:
    found: set[Path] = set()
    for rel in DOC_DIRS:
        found.update((ROOT / rel).rglob("*.md"))
    found.update(ROOT / rel for rel in DOC_FILES)
    result = []
    for path in sorted(found):
        rel = path.relative_to(ROOT).as_posix()
        if rel in EXCLUDED or rel.startswith(EXCLUDED_DIRS):
            continue
        result.append(path)
    return result


def _pair(path: Path) -> Path:
    name = path.name
    if name.endswith(".en.md"):
        return path.with_name(name[: -len(".en.md")] + ".md")
    return path.with_name(name[: -len(".md")] + ".en.md")


def _strip_code(text: str) -> str:
    lines, in_code = [], False
    for line in text.splitlines():
        if _FENCE.match(line.strip()):
            in_code = not in_code
            continue
        if not in_code:
            lines.append(line)
    return "\n".join(lines)


def _headings(text: str) -> list[str]:
    return [m.group(1) for line in _strip_code(text).splitlines() if (m := _HEADING.match(line))]


def _code_blocks(text: str) -> int:
    return sum(1 for line in text.splitlines() if _FENCE.match(line.strip())) // 2


def _slug(heading: str) -> str:
    heading = re.sub(r"[`*]", "", heading.strip().lower())
    heading = re.sub(r"[^\w\- ]", "", heading)
    return heading.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    text = _strip_code(path.read_text(encoding="utf-8"))
    return {_slug(m.group(2)) for line in text.splitlines() if (m := _HEADING.match(line))}


class PublicDocsStructureTests(unittest.TestCase):
    def test_every_public_doc_has_its_language_pair(self) -> None:
        docs = _public_docs()
        self.assertGreater(len(docs), 50)
        for path in docs:
            with self.subTest(doc=path.relative_to(ROOT).as_posix()):
                self.assertTrue(_pair(path).is_file(), f"falta el par de idioma: {_pair(path).name}")

    def test_language_switcher_points_to_the_pair(self) -> None:
        for path in _public_docs():
            with self.subTest(doc=path.relative_to(ROOT).as_posix()):
                head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:16])
                self.assertIn("🌐", head)
                pair = _pair(path).name
                self.assertTrue(
                    f"({pair})" in head or f'href="{pair}"' in head,
                    f"el selector de idioma no enlaza a {pair}",
                )

    def test_pairs_keep_the_same_structure(self) -> None:
        for path in _public_docs():
            if path.name.endswith(".en.md") or not _pair(path).is_file():
                continue
            es = path.read_text(encoding="utf-8")
            en = _pair(path).read_text(encoding="utf-8")
            with self.subTest(doc=path.relative_to(ROOT).as_posix()):
                self.assertEqual(_headings(es), _headings(en), "los encabezados del par no coinciden en nivel")
                self.assertEqual(_code_blocks(es), _code_blocks(en), "los bloques de codigo del par no coinciden")

    def test_relative_links_resolve_and_never_point_to_internal(self) -> None:
        for path in _public_docs():
            text = _strip_code(path.read_text(encoding="utf-8"))
            for match in _LINK.finditer(text):
                target = match.group(1) or match.group(2)
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                with self.subTest(doc=path.relative_to(ROOT).as_posix(), link=target):
                    self.assertNotIn("internal/", target)
                    file_part, _, anchor = target.partition("#")
                    resolved = (path.parent / file_part).resolve() if file_part else path
                    self.assertTrue(resolved.exists(), f"enlace roto: {target}")
                    if anchor and resolved.suffix == ".md":
                        self.assertIn(anchor, _anchors(resolved), f"ancla inexistente: {target}")


if __name__ == "__main__":
    unittest.main()
