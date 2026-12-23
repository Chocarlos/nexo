"""Bloque 4: foto del workspace antes/despues de un turno (diff real, venga de donde venga)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

import pytest

import nexo.workspace_diff as workspace_diff
from nexo.workspace_diff import MAX_TEXT_BYTES, WorkspaceSnapshot


def _write(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def test_sin_cambios_no_hay_diff(tmp_path: Path) -> None:
    _write(tmp_path, "a.py", "x = 1\n")

    diff = WorkspaceSnapshot.take(tmp_path).diff_to(WorkspaceSnapshot.take(tmp_path))

    assert diff.changes == () and diff.paths == () and diff.text == ""


def test_modificado_agregado_y_borrado_con_su_diff(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/mod.py", "def f():\n    return 1\n")
    _write(tmp_path, "viejo.txt", "adios\n")
    before = WorkspaceSnapshot.take(tmp_path)

    _write(tmp_path, "pkg/mod.py", "def f():\n    return 2\n")
    _write(tmp_path, "nuevo.txt", "hola\n")
    (tmp_path / "viejo.txt").unlink()
    diff = before.diff_to(WorkspaceSnapshot.take(tmp_path))

    assert [(c.path, c.kind) for c in diff.changes] == [
        ("nuevo.txt", "added"),
        ("pkg/mod.py", "modified"),
        ("viejo.txt", "deleted"),
    ]
    assert diff.paths == ("nuevo.txt", "pkg/mod.py", "viejo.txt")
    assert "--- /dev/null\n+++ b/nuevo.txt" in diff.text and "+hola" in diff.text
    assert "--- a/pkg/mod.py\n+++ b/pkg/mod.py" in diff.text and "-    return 1\n+    return 2" in diff.text
    assert "--- a/viejo.txt\n+++ /dev/null" in diff.text and "-adios" in diff.text


def test_reescribir_el_mismo_contenido_no_cuenta_como_cambio(tmp_path: Path) -> None:
    path = _write(tmp_path, "a.py", "x = 1\n")
    before = WorkspaceSnapshot.take(tmp_path)

    _write(tmp_path, "a.py", "x = 1\n")  # write_bytes: write_text traduciria \n a \r\n en Windows
    os.utime(path, ns=(1, 1))  # mtime distinto, contenido identico

    assert before.diff_to(WorkspaceSnapshot.take(tmp_path)).changes == ()


def test_carpetas_ignoradas_y_enlaces_no_se_miran(tmp_path: Path) -> None:
    _write(tmp_path, "src/a.py", "1\n")
    for ignored in (".git/config", "node_modules/x/index.js", ".venv/lib/x.py", "__pycache__/a.pyc"):
        _write(tmp_path, ignored, "v1\n")
    before = WorkspaceSnapshot.take(tmp_path)

    for ignored in (".git/config", "node_modules/x/index.js", ".venv/lib/x.py", "__pycache__/a.pyc"):
        _write(tmp_path, ignored, "v2 distinto\n")
    diff = before.diff_to(WorkspaceSnapshot.take(tmp_path))

    assert diff.changes == ()
    assert set(before.entries) == {"src/a.py"}


def test_un_archivo_binario_o_grande_aparece_sin_diff(tmp_path: Path) -> None:
    _write(tmp_path, "img.bin", b"\x00\x01\x02 antes")
    _write(tmp_path, "grande.txt", "a" * (MAX_TEXT_BYTES + 10))
    before = WorkspaceSnapshot.take(tmp_path)

    _write(tmp_path, "img.bin", b"\x00\x01\x02 despues, mas largo")
    _write(tmp_path, "grande.txt", "b" * (MAX_TEXT_BYTES + 20))
    diff = before.diff_to(WorkspaceSnapshot.take(tmp_path))

    assert [(c.path, c.kind, c.diff) for c in diff.changes] == [
        ("grande.txt", "modified", ""),
        ("img.bin", "modified", ""),
    ]
    assert diff.text == ""


def test_el_diff_total_se_acota_con_aviso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_diff, "DIFF_CHAR_LIMIT", 300)
    for index in range(10):
        _write(tmp_path, f"f{index}.txt", "base\n")
    before = WorkspaceSnapshot.take(tmp_path)
    for index in range(10):
        _write(tmp_path, f"f{index}.txt", f"cambiado {index}\n" * 5)

    diff = before.diff_to(WorkspaceSnapshot.take(tmp_path))

    assert len(diff.changes) == 10 and len(diff.paths) == 10  # la lista de rutas es completa
    assert diff.diff_truncated is True
    assert len(diff.text) <= 300


def test_el_escaneo_se_acota_y_lo_avisa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_diff, "MAX_FILES", 3)
    for index in range(8):
        _write(tmp_path, f"f{index}.txt", "x\n")

    snapshot = WorkspaceSnapshot.take(tmp_path)

    assert len(snapshot.entries) == 3 and snapshot.truncated is True
    assert snapshot.diff_to(snapshot).scan_truncated is True


def test_las_rutas_son_relativas_y_con_barras(tmp_path: Path) -> None:
    _write(tmp_path, "a/b/c.py", "1\n")

    assert set(WorkspaceSnapshot.take(tmp_path).entries) == {"a/b/c.py"}


def test_un_directorio_enlazado_no_se_sigue(tmp_path: Path) -> None:
    outside = tmp_path / "fuera"
    _write(outside, "secreto.txt", "x\n")
    project = tmp_path / "proyecto"
    project.mkdir()
    _write(project, "a.py", "1\n")
    try:
        (project / "enlace").symlink_to(outside, target_is_directory=True)
    except OSError:
        raise unittest.SkipTest("sin permisos para crear enlaces simbolicos") from None

    assert set(WorkspaceSnapshot.take(project).entries) == {"a.py"}
