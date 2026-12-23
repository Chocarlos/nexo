"""Regresion A12 (informe #25 5.3): digest de arbol ambiguo en extras/skills.

El digest v1 concatenaba nombre (con longitud) + contenido SIN framing: el
contenido de un archivo podia absorber la cabecera forjada del siguiente, de
modo que "mover el contenido de b.txt a a.txt y borrar b" dejaba el mismo
digest y el arbol alterado verificaba como instalado. v2 etiqueta el esquema y
prefija el tamano de cada contenido: la serializacion deja de ser ambigua.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo import __version__
from nexo.extras.manager import ExtraManager, _tree_sha256, _tree_sha256_legacy
from nexo.skills.loader import _digest_tree


def _framed(name: str, content: bytes) -> bytes:
    encoded = name.encode("utf-8")
    return len(encoded).to_bytes(4, "big") + encoded + content


def _write_tree(root: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def test_tree_digest_v2_rejects_ambiguity_accepted_by_legacy(tmp_path: Path) -> None:
    original = tmp_path / "original"
    altered = tmp_path / "altered"
    _write_tree(original, {"a.txt": b"A-content", "b.txt": b"B-content"})
    # Ataque v1: a.txt absorbe la cabecera forjada de b.txt y b.txt desaparece.
    _write_tree(altered, {"a.txt": b"A-content" + _framed("b.txt", b"B-content")})

    # Control del rig: la ambiguedad existia realmente en v1.
    assert _tree_sha256_legacy(original) == _tree_sha256_legacy(altered)
    # v2 distingue los dos arboles.
    assert _tree_sha256(original) != _tree_sha256(altered)


def test_skill_tree_digest_v2_rejects_the_same_ambiguity(tmp_path: Path) -> None:
    original = tmp_path / "skill-original"
    altered = tmp_path / "skill-altered"
    _write_tree(original, {"SKILL.md": b"guia", "res/extra.md": b"recurso"})
    _write_tree(altered, {"SKILL.md": b"guia" + _framed("res/extra.md", b"recurso")})

    assert _digest_tree(original) != _digest_tree(altered)


def test_installed_extra_tampered_via_v1_ambiguity_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "extras"
    archive = tmp_path / "demo.zip"
    manifest = {"id": "demo", "version": "1.0.0", "core_version": __version__, "description": "demo extra"}
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest))
        bundle.writestr("data/a.txt", "A-content")
        bundle.writestr("data/b.txt", "B-content")
    manager = ExtraManager(root)
    record = manager.install(archive)
    assert manager.verify("demo").status == "installed"

    forged = (record.root / "data" / "a.txt").read_bytes() + _framed("b.txt", b"B-content")
    (record.root / "data" / "a.txt").write_bytes(forged)
    (record.root / "data" / "b.txt").unlink()

    tampered = [item for item in manager.list_installed() if item.manifest.extra_id == "demo"][0]
    assert tampered.status == "tampered"
    try:
        manager.verify("demo")
    except ValueError:
        pass
    else:  # pragma: no cover - el rig debe fallar aqui
        raise AssertionError("verify debia rechazar el arbol alterado por ambiguedad v1")


def test_legacy_state_migrates_to_v2_without_false_tampered(tmp_path: Path) -> None:
    with TemporaryDirectory() as temp:
        root = Path(temp)
        archive = root / "demo.zip"
        manifest = {"id": "demo", "version": "1.0.0", "core_version": __version__, "description": "demo extra"}
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps(manifest))
            bundle.writestr("data/a.txt", "A-content")
        manager = ExtraManager(root)
        record = manager.install(archive)

        # Simula un estado persistido antes del esquema v2.
        state = manager._read_state()  # noqa: SLF001
        for item in state:
            item["tree_sha256"] = _tree_sha256_legacy(record.root)
        manager._write_state(state)  # noqa: SLF001

        migrated = [item for item in manager.list_installed() if item.manifest.extra_id == "demo"][0]
        assert migrated.status == "installed"

        # El estado quedo re-escrito con el digest v2 del arbol actual.
        rewritten = [item for item in manager._read_state() if item.get("manifest", {}).get("id") == "demo"][0]  # noqa: SLF001
        assert rewritten["tree_sha256"] == _tree_sha256(record.root)

        # Y un tamper REAL despues de la migracion sigue detectandose.
        (record.root / "data" / "a.txt").write_text("evil", encoding="utf-8")
        after = [item for item in manager.list_installed() if item.manifest.extra_id == "demo"][0]
        assert after.status == "tampered"
