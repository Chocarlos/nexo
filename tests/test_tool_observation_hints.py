"""Plus 3 (y base de los pies de impacto/memoria): pistas de observacion del arnes.

Cubre el aviso de sintaxis tras escribir un archivo, los imports locales que no
existen, los limites (tamano, binario, tipo desconocido) y el gancho que solo
actua con fuentes de agente.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexo.code_graph_ts import tree_sitter_available
from nexo.filesystem_scope import FilesystemLocation
from nexo.tool_observation_hints import (
    AGENT_HINT_SOURCES,
    apply_observation_hints,
    post_write_diagnostics,
)
from nexo.tool_read_window import MAX_PY_SOURCE_BYTES
from nexo.tools import ToolResult


def _write(tmp_path: Path, rel: str, content: str | bytes) -> Path:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _diagnose(tmp_path: Path, rel: str, content: str | bytes) -> str:
    path = _write(tmp_path, rel, content)
    return post_write_diagnostics(path, rel, project_root=tmp_path)


# ───────────────────────── Python ─────────────────────────


def test_python_roto_da_ruta_linea_columna_y_marcador(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "pkg/mod.py", "x = 1\ndef roto(:\n    pass\n")

    assert alert.startswith("[Alerta AST] pkg/mod.py:2:")
    assert "SyntaxError" in alert
    assert "El archivo quedo escrito asi" in alert
    assert "    2: def roto(:" in alert
    assert alert.splitlines()[-1].strip() == "^"


def test_python_con_indentacion_rota_nombra_el_error(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "mod.py", "def f():\nreturn 1\n")

    assert alert.startswith("[Alerta AST] mod.py:2")
    assert "IndentationError" in alert


def test_python_valido_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "mod.py", "import os\n\n\ndef f() -> int:\n    return 1\n") == ""


def test_python_con_bom_utf8_no_da_falsa_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "mod.py", "﻿x = 1\n") == ""


def test_import_local_inexistente_se_avisa_con_lo_que_falta(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    _write(tmp_path, "pkg/real.py", "VALOR = 1\n")
    alert = _diagnose(
        tmp_path,
        "pkg/use.py",
        "import os\nfrom pkg.real import VALOR\nfrom pkg.missing import nada\nimport pkg.sub.hondo\n",
    )

    assert "[Alerta import] pkg/use.py:3 import local no resuelto: pkg.missing" in alert
    assert "no existe pkg/missing.py ni pkg/missing/" in alert
    assert (
        "[Alerta import] pkg/use.py:4 import local no resuelto: pkg.sub.hondo (no existe el paquete pkg/sub/)" in alert
    )
    assert "no resuelto: pkg.real" not in alert
    assert "no resuelto: os" not in alert


def test_import_local_dentro_de_try_importerror_no_se_avisa(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    alert = _diagnose(
        tmp_path,
        "pkg/use.py",
        "try:\n    from pkg.missing import nada\nexcept ImportError:\n    nada = None\n",
    )

    assert alert == ""


def test_imports_relativos_y_externos_no_se_comprueban(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    alert = _diagnose(tmp_path, "pkg/use.py", "from . import hermano\nimport numpy\nfrom requests.adapters import X\n")

    assert alert == ""


def test_import_a_un_modulo_recien_creado_en_el_turno_resuelve_sin_grafo(tmp_path: Path) -> None:
    # El grafo y el inventario van por detras justo cuando el turno crea modulos: se lee el disco.
    _write(tmp_path, "pkg/__init__.py", "")
    _write(tmp_path, "pkg/nuevo.py", "VALOR = 1\n")

    assert _diagnose(tmp_path, "pkg/use.py", "from pkg.nuevo import VALOR\n") == ""


def test_extension_nativa_cuenta_como_modulo(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    _write(tmp_path, "pkg/rapido.cp312-win_amd64.pyd", b"MZ")
    _write(tmp_path, "pkg/rapido.pyi", "x: int\n")

    assert _diagnose(tmp_path, "pkg/use.py", "from pkg.rapido import x\n") == ""


def test_fuera_del_workspace_solo_se_comprueba_la_sintaxis(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _write(workspace, "pkg/__init__.py", "")
    outside = _write(tmp_path, "otro/use.py", "from pkg.missing import nada\n")

    assert post_write_diagnostics(outside, "otro/use.py", project_root=workspace) == ""


def test_sin_raiz_de_proyecto_solo_se_comprueba_la_sintaxis(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    path = _write(tmp_path, "pkg/use.py", "from pkg.missing import nada\n")

    assert post_write_diagnostics(path, "pkg/use.py") == ""


# ───────────────────────── JSON / YAML / TOML ─────────────────────────


def test_json_roto_da_linea_y_columna(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "data.json", '{\n  "a": 1,\n}\n')

    assert alert.startswith("[Alerta JSON] data.json:3")
    assert "JSONDecodeError" in alert


def test_json_valido_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "data.json", '{"a": [1, 2, {"b": null}]}') == ""


@pytest.mark.parametrize("rel", ["tsconfig.json", "tsconfig.build.json", ".vscode/settings.json"])
def test_json_con_comentarios_por_convencion_no_se_valida(tmp_path: Path, rel: str) -> None:
    assert _diagnose(tmp_path, rel, '{\n  // comentario\n  "a": 1,\n}\n') == ""


def test_yaml_roto_da_alerta(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "ci.yml", "a: [1, 2\nb: 3\n")

    assert alert.startswith("[Alerta YAML] ci.yml:")
    assert "El archivo quedo escrito asi" in alert


def test_yaml_valido_multidocumento_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "k8s.yaml", "a: 1\n---\nb:\n  - x\n  - y\n") == ""


def test_yaml_con_etiquetas_propias_o_plantilla_no_da_falsa_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "cf.yaml", "Valor: !Ref Otro\n") == ""
    assert _diagnose(tmp_path, "tpl.yaml", "a: {{ .Values.x }}\n  b: [\n") == ""


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib llega con Python 3.11")
def test_toml_roto_da_linea_y_columna(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "config.toml", "[seccion]\nclave = \n")

    assert alert.startswith("[Alerta TOML] config.toml:2")
    assert "TOMLDecodeError" in alert


def test_toml_valido_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "config.toml", '[seccion]\nclave = "valor"\n') == ""


# ───────────────────────── TS / JS (solo con el extra graph-ts) ─────────────────────────


@pytest.mark.skipif(not tree_sitter_available(), reason="extra graph-ts no instalado")
def test_typescript_roto_da_alerta_con_el_extra(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "src/app.ts", "export function f( {\n  return 1;\n}\n")

    assert alert.startswith("[Alerta AST] src/app.ts:")
    assert "tree-sitter" in alert


@pytest.mark.skipif(not tree_sitter_available(), reason="extra graph-ts no instalado")
def test_typescript_valido_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "src/app.tsx", "export const A = () => <div>{1}</div>;\n") == ""


def test_typescript_sin_el_extra_se_omite(tmp_path: Path) -> None:
    with patch("nexo.code_graph_ts._runtime", return_value=None):
        assert _diagnose(tmp_path, "src/app.ts", "export function f( {\n") == ""


# ───────────────────────── limites ─────────────────────────


def test_python_mayor_de_512kb_se_omite(tmp_path: Path) -> None:
    grande = "x = 1\n" * (MAX_PY_SOURCE_BYTES // 6 + 10) + "def roto(:\n"

    assert len(grande.encode("utf-8")) > MAX_PY_SOURCE_BYTES
    assert _diagnose(tmp_path, "grande.py", grande) == ""


def test_archivo_binario_con_extension_de_codigo_se_omite(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "raro.py", b"def roto(:\x00\x01\x02") == ""


def test_tipo_desconocido_o_archivo_inexistente_no_da_alerta(tmp_path: Path) -> None:
    assert _diagnose(tmp_path, "notas.md", "def roto(:") == ""
    assert post_write_diagnostics(tmp_path / "no_existe.py", "no_existe.py", project_root=tmp_path) == ""


def test_la_linea_larga_se_recorta_y_el_marcador_no_se_sale(tmp_path: Path) -> None:
    alert = _diagnose(tmp_path, "mod.py", "x = " + "1 + " * 200 + "(\n")

    assert alert.startswith("[Alerta AST] mod.py:1")
    assert max(len(line) for line in alert.splitlines()[1:]) <= 7 + 160 + 2


# ───────────────────────── gancho del registry ─────────────────────────


def _registry(root: Path, location: FilesystemLocation = FilesystemLocation.PROJECT) -> SimpleNamespace:
    resolved = SimpleNamespace(location=location, authorization_root=root)
    return SimpleNamespace(filesystem_scope_resolver=SimpleNamespace(resolve=lambda _path: resolved))


def _write_result(path: Path, name: str = "apply_file_diff", status: str = "ok") -> ToolResult:
    return ToolResult(name, status, "Diff aplicado.", {"path": str(path), "bytes": 12})


def test_el_gancho_anade_la_alerta_a_la_salida_y_a_los_artifacts(tmp_path: Path) -> None:
    path = _write(tmp_path, "mod.py", "def roto(:\n")
    original = _write_result(path)

    result = apply_observation_hints(
        _registry(tmp_path), "apply_file_diff", {"path": "mod.py"}, original, "turn_tool_loop"
    )

    assert result.status == "ok"  # la escritura ocurrio: el estado no cambia
    assert result.output.startswith("Diff aplicado.\n[Alerta AST] mod.py:1")
    assert result.artifacts["post_write_diagnostics"].startswith("[Alerta AST] mod.py:1")
    assert result.artifacts["bytes"] == 12
    assert original.output == "Diff aplicado."  # el resultado original no se muta


@pytest.mark.parametrize("source", ["http", "mcp", "composer", "remote", "mission_controller", "unknown", ""])
def test_el_gancho_no_actua_con_fuentes_que_no_son_de_agente(tmp_path: Path, source: str) -> None:
    path = _write(tmp_path, "mod.py", "def roto(:\n")
    original = _write_result(path, "write_file")

    assert apply_observation_hints(_registry(tmp_path), "write_file", {"path": "mod.py"}, original, source) is original


@pytest.mark.parametrize("source", sorted(AGENT_HINT_SOURCES))
def test_el_gancho_actua_con_todas_las_fuentes_de_agente(tmp_path: Path, source: str) -> None:
    path = _write(tmp_path, "mod.py", "def roto(:\n")

    result = apply_observation_hints(
        _registry(tmp_path), "write_file", {"path": "mod.py"}, _write_result(path, "write_file"), source
    )

    assert "[Alerta AST]" in result.output


def test_el_gancho_ignora_resultados_fallidos_y_otras_tools(tmp_path: Path) -> None:
    path = _write(tmp_path, "mod.py", "def roto(:\n")
    failed = _write_result(path, status="failed")
    other = _write_result(path, "list_dir")

    assert apply_observation_hints(_registry(tmp_path), "apply_file_diff", {}, failed, "turn_tool_loop") is failed
    assert apply_observation_hints(_registry(tmp_path), "list_dir", {}, other, "turn_tool_loop") is other


def test_escritura_valida_devuelve_el_mismo_resultado(tmp_path: Path) -> None:
    path = _write(tmp_path, "mod.py", "x = 1\n")
    original = _write_result(path, "write_file")

    assert (
        apply_observation_hints(_registry(tmp_path), "write_file", {"path": "mod.py"}, original, "turn_tool_loop")
        is original
    )


@pytest.mark.parametrize("location", [FilesystemLocation.EXTERNAL, FilesystemLocation.SCRATCH])
def test_el_gancho_no_comprueba_imports_fuera_del_codigo_del_usuario(
    tmp_path: Path, location: FilesystemLocation
) -> None:
    _write(tmp_path, "pkg/__init__.py", "")
    suelto = _write(tmp_path, "pkg/use.py", "from pkg.missing import nada\n")
    roto = _write(tmp_path, "pkg/roto.py", "def roto(:\n")
    registry = _registry(tmp_path, location)

    sin_cambios = _write_result(suelto, "write_file")
    assert apply_observation_hints(registry, "write_file", {"path": "pkg/use.py"}, sin_cambios, "turn_tool_loop") is (
        sin_cambios
    )
    con_sintaxis = apply_observation_hints(
        registry, "write_file", {"path": "pkg/roto.py"}, _write_result(roto, "write_file"), "turn_tool_loop"
    )
    assert "[Alerta AST] pkg/roto.py:1" in con_sintaxis.output


def test_un_fallo_interno_nunca_tumba_la_tool(tmp_path: Path) -> None:
    path = _write(tmp_path, "mod.py", "def roto(:\n")
    original = _write_result(path)

    with patch("nexo.tool_observation_hints.post_write_diagnostics", side_effect=RuntimeError("boom")):
        result = apply_observation_hints(_registry(tmp_path), "apply_file_diff", {}, original, "turn_tool_loop")

    assert result is original
