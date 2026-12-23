"""Comportamiento real del extractor universal; solo se simulan los backends opcionales ausentes."""

from __future__ import annotations

import gzip
import io
import json
import sqlite3
import struct
import subprocess
import sys
import tarfile
import threading
import types
import wave
import zipfile
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from nexo.extras import universal_file_extraction as ue
from nexo.extras.universal_file_extraction import (
    UniversalExtractionLimits,
    UniversalFileExtractor,
    detect_file_type,
)
from nexo.file_extraction import FileExtractionCancelled

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def make_limits(**overrides: Any) -> UniversalExtractionLimits:
    values: dict[str, Any] = {
        "max_chars": 50_000,
        "max_complex_file_bytes": 4 * 1024 * 1024,
        "max_xml_member_bytes": 1024 * 1024,
    }
    values.update(overrides)
    return UniversalExtractionLimits(**values)


def extract(
    data: bytes,
    name: str,
    *,
    mime: str = "",
    limits: UniversalExtractionLimits | None = None,
    **kwargs: Any,
) -> tuple[ue.DetectedFileType, ue.UniversalExtraction | None]:
    return UniversalFileExtractor().try_extract(
        io.BytesIO(data),
        display_name=name,
        supplied_mime=mime,
        size_bytes=len(data),
        limits=limits or make_limits(),
        **kwargs,
    )


def extract_ok(data: bytes, name: str, **kwargs: Any) -> ue.UniversalExtraction:
    _detected, result = extract(data, name, **kwargs)
    assert result is not None
    return result


def make_zip(members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def make_tar(members: dict[str, bytes], mode: str = "w") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def fake_modules(monkeypatch: pytest.MonkeyPatch, **modules: object) -> None:
    """Sustituye importlib solo dentro del modulo bajo prueba; lo no listado falla como si faltase."""

    def import_module(name: str) -> object:
        if name in modules:
            module = modules[name]
            if isinstance(module, BaseException):
                raise module
            return module
        raise ImportError(f"No module named {name!r}")

    monkeypatch.setattr(ue, "importlib", types.SimpleNamespace(import_module=import_module))


# --- deteccion de formato --------------------------------------------------


@pytest.mark.parametrize(
    ("header", "name", "signature", "family", "mime"),
    [
        (b"%PDF-1.7 ...", "x.bin", "pdf", "pdf", "application/pdf"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1....", "x.doc", "ole-cfb", "legacy_office", "application/x-ole-storage"),
        (PNG, "x.bin", "png", "image", "image/png"),
        (b"\xff\xd8\xff\xe0jfif", "x.bin", "jpeg", "image", "image/jpeg"),
        (b"GIF89a....", "x.bin", "gif", "image", "image/gif"),
        (b"II*\x00....", "x.bin", "tiff", "image", "image/tiff"),
        (b"MM\x00*....", "x.bin", "tiff", "image", "image/tiff"),
        (b"SQLite format 3\x00....", "x.bin", "sqlite3", "database", "application/vnd.sqlite3"),
        (b"\x1f\x8b\x08....", "x.bin", "gzip", "archive", "application/gzip"),
        (b"7z\xbc\xaf'\x1c....", "x.bin", "7zip", "archive", "application/x-7z-compressed"),
        (b"\x7fELF\x02\x01", "x.bin", "elf", "executable", "application/x-elf"),
        (b"MZ\x90\0", "x.bin", "pe-dos", "executable", "application/vnd.microsoft.portable-executable"),
        (b"\x89HDF\r\n\x1a\n....", "x.bin", "hdf5", "scientific", "application/x-hdf5"),
        (b"CDF\x01....", "x.bin", "netcdf", "scientific", "application/x-netcdf"),
        (b"CDF\x02....", "x.bin", "netcdf", "scientific", "application/x-netcdf"),
        (b"PAR1....", "x.bin", "parquet", "scientific", "application/vnd.apache.parquet"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "x.bin", "wave", "audio", "audio/wav"),
        (b"RIFF\x00\x00\x00\x00AVI LIST", "x.bin", "avi", "video", "video/x-msvideo"),
        (b"fLaC....", "x.bin", "flac", "audio", "audio/flac"),
        (b"OggS....", "x.bin", "ogg", "audio", "audio/ogg"),
        (b"\x00\x00\x00\x18ftypmp42", "x.bin", "iso-bmff", "video", "video/mp4"),
        (b"\x1aE\xdf\xa3....", "x.bin", "matroska", "video", "video/x-matroska"),
        (b"OTTO....", "x.bin", "font", "font", "font/otf"),
        (b"wOF2....", "x.bin", "font", "font", "font/otf"),
        (b'  <svg xmlns="http://www.w3.org/2000/svg"/>', "x.bin", "svg", "vector", "image/svg+xml"),
        (b'<?xml version="1.0"?><SVG/>', "x.bin", "svg", "vector", "image/svg+xml"),
    ],
)
def test_signatures_win_over_declared_names(header: bytes, name: str, signature: str, family: str, mime: str) -> None:
    detected = detect_file_type(io.BytesIO(header), display_name=name, supplied_mime="")
    assert (detected.signature, detected.family, detected.mime_type) == (signature, family, mime)


def test_detection_rewinds_the_stream_and_reports_unknown_when_nothing_matches() -> None:
    stream = io.BytesIO(b"texto plano sin firma")
    stream.seek(5)
    detected = detect_file_type(stream, display_name="notas.TXT", supplied_mime="Text/Plain")
    assert stream.tell() == 0
    assert detected.signature == "unknown"
    assert detected.family == "text"
    assert detected.mime_type == "text/plain"
    assert detected.suffix == ".txt"
    assert detected.warnings == ()


def test_unknown_without_mime_defaults_to_octet_stream() -> None:
    detected = detect_file_type(io.BytesIO(b"\x01\x02"), display_name="blob", supplied_mime="")
    assert (detected.family, detected.mime_type, detected.suffix) == ("unknown", "application/octet-stream", "")


def test_mismatch_between_extension_and_signature_warns_and_uses_the_signature() -> None:
    detected = detect_file_type(io.BytesIO(PNG), display_name="informe.pdf", supplied_mime="")
    assert detected.family == "image"
    assert len(detected.warnings) == 1
    assert "png" in detected.warnings[0] and "pdf" in detected.warnings[0]


def test_matching_declared_family_does_not_warn() -> None:
    detected = detect_file_type(io.BytesIO(PNG), display_name="foto.png", supplied_mime="image/png")
    assert detected.warnings == ()


@pytest.mark.parametrize(
    ("members", "suffix", "family"),
    [
        ({"word/document.xml": b"<w/>"}, ".docx", "office"),
        ({"xl/workbook.xml": b"<w/>"}, ".xlsx", "office"),
        ({"ppt/presentation.xml": b"<w/>"}, ".pptx", "office"),
        ({"META-INF/container.xml": b"<c/>"}, ".bin", "ebook"),
        ({"chapter.xhtml": b"<p/>"}, ".epub", "ebook"),
        ({"content.xml": b"<c/>", "META-INF/manifest.xml": b"<m/>"}, ".odt", "odf"),
        ({"readme.txt": b"hola"}, ".zip", "archive"),
    ],
)
def test_zip_container_family_is_decided_from_its_members(members: dict[str, bytes], suffix: str, family: str) -> None:
    detected = detect_file_type(io.BytesIO(make_zip(members)), display_name="f" + suffix, supplied_mime="")
    assert detected.signature == "zip"
    assert detected.family == family


def test_truncated_pk_header_degrades_to_archive_and_rewinds() -> None:
    stream = io.BytesIO(b"PK\x03\x04garbage-not-a-zip")
    detected = detect_file_type(stream, display_name="x.zip", supplied_mime="")
    assert detected.family == "archive"
    assert stream.tell() == 0


@pytest.mark.parametrize(
    ("name", "mime", "family"),
    [
        ("a.pdf", "", "pdf"),
        ("a.bin", "application/pdf", "pdf"),
        ("a.docx", "", "office"),
        ("a.doc", "", "legacy_office"),
        ("a.svg", "", "vector"),
        ("a.csv", "", "structured_text"),
        ("a.tgz", "", "archive"),
        ("a.eml", "", "email"),
        ("a.epub", "", "ebook"),
        ("a.ods", "", "odf"),
        ("a.heic", "", "image"),
        ("a.bin", "image/x-custom", "image"),
        ("a.m4a", "", "audio"),
        ("a.bin", "audio/x-custom", "audio"),
        ("a.mkv", "", "video"),
        ("a.gpkg", "", "database"),
        ("a.feather", "", "scientific"),
        ("a.dll", "", "executable"),
        ("a.woff2", "", "font"),
        ("a.step", "", "cad_3d"),
        ("a.bin", "text/markdown", "text"),
        ("a.bin", "", "unknown"),
    ],
)
def test_family_from_declared_suffix_or_mime(name: str, mime: str, family: str) -> None:
    detected = detect_file_type(io.BytesIO(b"\x00\x01"), display_name=name, supplied_mime=mime)
    assert detected.family == family


# --- texto estructurado ----------------------------------------------------


def test_csv_is_sniffed_and_rendered_as_tab_separated_rows() -> None:
    result = extract_ok(b"nombre;edad\nAna;30\nLuis;41\n", "datos.csv")
    assert result.extractor == "tabular"
    assert result.text == "nombre\tedad\nAna\t30\nLuis\t41"
    assert result.metadata["records"] == 3
    assert result.metadata["columns"] == 2
    assert result.metadata["family"] == "structured_text"
    assert result.metadata["encoding"] == "utf-8-sig"
    assert result.status == "extracted"


def test_tsv_uses_tab_dialect_and_flattens_embedded_newlines() -> None:
    result = extract_ok(b'a\tb\n"x\ny"\tz\n', "datos.tsv")
    assert result.extractor == "tabular"
    assert result.text.splitlines() == ["a\tb", "x y\tz"]


def test_csv_row_and_cell_limits_stop_rendering() -> None:
    body = b"\n".join(b"a,b,c" for _ in range(50))
    by_rows = extract_ok(body, "d.csv", limits=make_limits(max_rows=5))
    assert by_rows.metadata["records"] == 5
    by_cells = extract_ok(body, "d.csv", limits=make_limits(max_cells=10))
    assert by_cells.metadata["records"] == 3  # 3 filas * 3 celdas; la cuarta pasaria de 10


def test_csv_that_cannot_be_sniffed_falls_back_to_bounded_text() -> None:
    result = extract_ok(b"sin delimitadores reconocibles", "raro.csv")
    assert result.extractor == "text_fallback"
    assert result.text == "sin delimitadores reconocibles"
    assert any("rechazo" in warning for warning in result.warnings)


def test_json_is_pretty_printed_with_shape_metadata() -> None:
    result = extract_ok(b'[{"a":1,"b":2},{"a":3}]', "d.json")
    assert result.extractor == "json"
    assert json.loads(result.text) == [{"a": 1, "b": 2}, {"a": 3}]
    assert "\n  " in result.text
    assert (result.metadata["records"], result.metadata["columns"]) == (2, 2)


def test_json_shapes_for_object_and_scalar() -> None:
    assert ue._json_shape({"a": 1, "b": 2}) == {"records": 1, "columns": 2}
    assert ue._json_shape([1, 2, 3]) == {"records": 3, "columns": 0}
    assert ue._json_shape("x") == {"records": 1, "columns": 1}


def test_geojson_has_its_own_extractor_name() -> None:
    result = extract_ok(b'{"type":"FeatureCollection","features":[]}', "mapa.geojson")
    assert result.extractor == "geojson"


def test_invalid_json_keeps_text_and_names_the_parser_error() -> None:
    result = extract_ok(b'{"a": ', "roto.json")
    assert result.extractor == "text_fallback"
    assert result.text == '{"a": '
    assert any("JSONDecodeError" in warning for warning in result.warnings)


def test_jsonl_skips_blank_lines_and_honours_row_limit() -> None:
    lines = b'{"i":1}\n\n{"i":2}\n{"i":3}\n'
    result = extract_ok(lines, "log.jsonl", limits=make_limits(max_rows=2))
    assert result.text == '{"i": 1}\n{"i": 2}'
    assert result.metadata["records"] == 2
    assert "Se alcanzo el limite de registros JSONL." in result.warnings
    complete = extract_ok(lines, "log.ndjson")
    assert complete.metadata["records"] == 3
    assert complete.warnings == ()


def test_yaml_and_toml_preserve_original_text_and_report_shape() -> None:
    yaml_result = extract_ok(b"a: 1\nb:\n  - x\n", "c.yaml")
    assert (yaml_result.extractor, yaml_result.text) == ("yaml", "a: 1\nb:\n  - x\n")
    assert yaml_result.metadata["columns"] == 2
    toml_result = extract_ok(b'titulo = "x"\n[tabla]\nk = 1\n', "c.toml")
    assert toml_result.extractor == "toml"
    assert toml_result.metadata["columns"] == 2
    bad = extract_ok(b"titulo = = 3", "c.toml")
    assert bad.extractor == "text_fallback"
    assert any("TOMLDecodeError" in warning for warning in bad.warnings)


def test_unavailable_toml_parser_preserves_bounded_text_without_affecting_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", None)

    result = extract_ok(b'title = "example"\n', "settings.toml", limits=make_limits(max_chars=5))
    assert result.extractor == "text_fallback"
    assert result.status == "truncated"
    assert result.text == "title\n\n[contenido truncado]"
    assert "parser TOML no esta disponible" in result.degraded_reason
    assert "columns" not in result.metadata

    invalid_json = extract_ok(b'{"a": ', "roto.json")
    assert invalid_json.extractor == "text_fallback"
    assert any("JSONDecodeError" in warning for warning in invalid_json.warnings)


def test_toml_uses_available_backport_when_stdlib_parser_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_inputs: list[str] = []

    def load_settings(text: str) -> dict[str, int]:
        parse_inputs.append(text)
        return {"count": 3}

    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", types.SimpleNamespace(loads=load_settings))

    result = extract_ok(b"count = 3\n", "settings.toml")
    assert parse_inputs == ["count = 3\n"]
    assert result.extractor == "toml"
    assert result.text == "count = 3\n"
    assert result.metadata["columns"] == 1


def test_notebook_renders_cells_and_outputs() -> None:
    notebook = {
        "cells": [
            {"cell_type": "markdown", "source": ["# Titulo\n", "texto"]},
            {
                "cell_type": "code",
                "source": "print(1)",
                "outputs": [{"text": ["1\n"]}, {"text": "dos"}, "no-dict", {"data": {}}],
            },
            "no-dict",
        ]
    }
    result = extract_ok(json.dumps(notebook).encode(), "n.ipynb")
    assert result.extractor == "notebook"
    assert result.text == "## Celda 1 (markdown)\n# Titulo\ntexto\n\n## Celda 2 (code)\nprint(1)\n\nSalida:\n1\n\ndos"
    assert result.metadata["cells"] == 3


def test_notebook_without_cells_is_rejected_to_text_fallback() -> None:
    result = extract_ok(b'{"nbformat": 4}', "n.ipynb")
    assert result.extractor == "text_fallback"
    assert any("ValueError" in warning for warning in result.warnings)


def test_html_drops_script_and_style_and_counts_links() -> None:
    page = (
        b"<html><head><style>p{color:red}</style><script>alert(1)</script></head>"
        b"<body><h1>Hola &amp; adios</h1><p>uno</p><a href='x'>enlace</a><noscript>oculto</noscript>"
        b"<ul><li>a</li><li>b</li></ul></body></html>"
    )
    result = extract_ok(page, "p.html")
    assert result.extractor == "html"
    assert "alert" not in result.text and "color" not in result.text and "oculto" not in result.text
    assert "Hola & adios" in result.text
    assert "uno" in result.text and "enlace" in result.text
    assert result.metadata["links"] == 1


def test_rtf_is_stripped_of_control_words() -> None:
    rtf = rb"{\rtf1\ansi Hola \b mundo\b0\par segunda l\'edinea}"
    result = extract_ok(rtf, "d.rtf")
    assert result.extractor == "rtf"
    assert result.text == "Hola mundo\n segunda l?inea"


def test_svg_extracts_visible_text_nodes_or_explains_there_are_none() -> None:
    with_text = extract_ok(
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>Hola</text><g><text>Mundo</text></g></svg>', "a.svg"
    )
    assert with_text.extractor == "svg"
    assert with_text.text == "Hola\nMundo"
    assert with_text.metadata["elements"] == 4
    empty = extract_ok(b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', "b.svg")
    assert empty.text == "SVG valido sin nodos de texto visibles."


def test_xml_text_nodes_are_joined_and_invalid_xml_falls_back() -> None:
    result = extract_ok(b"<r><a> uno </a><b>dos</b></r>", "d.xml")
    assert (result.extractor, result.text) == ("xml", "uno\ndos")
    broken = extract_ok(b"<r><a></r>", "e.xml")
    assert broken.extractor == "text_fallback"
    assert any("ParseError" in warning for warning in broken.warnings)


def test_structured_text_is_truncated_to_max_chars_with_status() -> None:
    result = extract_ok(b"<r>" + b"<a>x</a>" * 50 + b"</r>", "d.xml", limits=make_limits(max_chars=10))
    assert result.status == "truncated"
    assert result.text.endswith("\n\n[contenido truncado]")
    assert result.text.startswith("x\nx\nx\nx\nx")
    assert len(result.text) == 10 + len("\n\n[contenido truncado]")


def test_structured_read_is_capped_by_complex_budget_and_raises_input_budget() -> None:
    payload = b'{"k": "' + b"a" * 100 + b'"}'
    with pytest.raises(ValueError, match="input_budget"):
        extract(payload, "d.json", limits=make_limits(max_complex_file_bytes=20))


def test_invalid_bytes_are_replaced_and_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_modules(monkeypatch)  # sin charset_normalizer
    result = extract_ok(b'{"a": "\xff\xfe\xfa"}', "d.json")
    assert result.metadata["encoding"] == "utf-8-replacement"
    assert any("reemplazo bytes invalidos" in warning for warning in result.warnings)


def test_signature_mismatch_warning_is_prepended_to_extractor_warnings() -> None:
    result = extract_ok(PNG, "falso.json")
    assert result.extractor == "text_fallback"
    assert "no coincide" in result.warnings[0]
    assert "rechazo" in result.warnings[-1]


# --- decodificacion --------------------------------------------------------


def test_decode_text_handles_bom_utf16_and_utf8() -> None:
    assert ue._decode_text("hola".encode("utf-16")) == ("hola", "utf-16", False)
    assert ue._decode_text(b"\xef\xbb\xbfhola") == ("hola", "utf-8-sig", False)
    assert ue._decode_text("ñandú".encode()) == ("ñandú", "utf-8-sig", False)


def test_decode_text_uses_charset_detection_for_legacy_encodings() -> None:
    raw = ("Información sobre la situación económica del país y la educación de los niños. " * 3).encode("latin-1")
    text, encoding, replaced = ue._decode_text(raw)
    assert "situación" in text and "educación" in text and not replaced
    assert encoding != "utf-8-replacement"


def test_decode_text_odd_length_utf16_bom_falls_through_to_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_modules(monkeypatch)
    text, encoding, replaced = ue._decode_text(b"\xff\xfeh\x00i")
    assert (encoding, replaced) == ("utf-8-replacement", True)
    assert "\ufffd" in text


def test_decode_text_survives_detector_that_finds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    detector = types.SimpleNamespace(from_bytes=lambda raw: types.SimpleNamespace(best=lambda: None))
    fake_modules(monkeypatch, charset_normalizer=detector)
    assert ue._decode_text(b"\xff\xff") == ("\ufffd\ufffd", "utf-8-replacement", True)


# --- archivos comprimidos --------------------------------------------------


def test_zip_lists_members_and_extracts_text_of_safe_ones() -> None:
    data = make_zip({"datos/a.json": b'{"k": "valor"}', "nota.txt": b"no se extrae", "dir/b.csv": b"x,y\n1,2\n"})
    detected, result = extract(data, "paquete.zip")
    assert detected.family == "archive"
    assert result is not None
    assert result.extractor == "archive"
    assert result.status == "extracted"
    assert "- datos/a.json (14 bytes)" in result.text
    assert "- nota.txt (12 bytes)" in result.text
    assert "## datos/a.json [structured_text]" in result.text
    assert '"k": "valor"' in result.text
    assert "## dir/b.csv [structured_text]" in result.text
    assert "no se extrae" not in result.text.split("Texto extraido")[1]
    assert result.metadata["members"] == 3
    assert result.metadata["expanded_bytes"] == 14 + 12 + 8
    assert result.metadata["encrypted_members"] == 0
    assert result.metadata["archive_depth"] == 0
    assert result.degraded_reason == ""
    assert "sin ejecutar ni importar" in result.warnings[0]


def test_zip_progress_callback_reports_every_member() -> None:
    events: list[tuple[str, int, int]] = []
    data = make_zip({"a.json": b"{}", "b.json": b"[]"})
    extract(data, "p.zip", progress_callback=lambda phase, done, total: events.append((phase, done, total)))
    assert events == [("archive", 1, 2), ("archive", 2, 2)]


def test_nested_archive_is_expanded_until_depth_limit() -> None:
    inner = make_zip({"in.json": b'{"profundo": true}'})
    outer = make_zip({"inner.zip": inner})
    shallow = extract_ok(outer, "o.zip", limits=make_limits(max_archive_depth=1))
    assert "profundo" not in shallow.text  # el hijo en depth=1 no se expande
    assert "- inner.zip" in shallow.text
    deep = extract_ok(outer, "o.zip")
    assert "profundo" in deep.text
    at_limit = extract_ok(inner, "i.zip", archive_depth=3)
    assert at_limit.status == "metadata_only"
    assert "limite de recursion" in at_limit.degraded_reason


def test_zip_with_path_traversal_member_is_rejected_as_unsafe() -> None:
    result = extract_ok(make_zip({"../evil.json": b"{}"}), "mal.zip")
    assert result.status == "failed"
    assert "ValueError" in result.degraded_reason
    assert "invalido o inseguro" in result.degraded_reason


@pytest.mark.parametrize("name", ["/abs.json", "C:/win.json", "a/../../b.json", "x\x00y.json"])
def test_unsafe_archive_names_are_not_accepted(name: str) -> None:
    assert ue._safe_archive_name(name) is None


def test_safe_archive_name_normalizes_separators_and_caps_length() -> None:
    assert ue._safe_archive_name("a//b.json") == "a/b.json"
    assert ue._safe_archive_name("dir\\sub\\a.txt") == "dir/sub/a.txt"
    assert ue._safe_archive_name("x" * 600) == "x" * 512
    assert ue._safe_archive_name("") is None


def test_zip_bomb_ratio_is_rejected_without_expanding() -> None:
    bomb = make_zip({"ceros.bin": b"\0" * 2_000_000})
    result = extract_ok(bomb, "bomba.zip")
    assert result.status == "failed"
    assert "inseguro" in result.degraded_reason
    assert result.metadata.get("expanded_bytes") is None


def test_zip_member_count_and_total_size_budgets() -> None:
    many = make_zip({f"f{i}.json": b"{}" for i in range(5)})
    assert extract_ok(many, "m.zip", limits=make_limits(max_archive_members=4)).status == "failed"
    big = make_zip({"a.bin": bytes(range(256)) * 8, "b.bin": bytes(range(255, -1, -1)) * 8}, zipfile.ZIP_STORED)
    assert extract_ok(big, "b.zip", limits=make_limits(max_archive_uncompressed_bytes=3000)).status == "failed"


def test_oversized_member_is_listed_but_not_loaded() -> None:
    payload = b'{"x": "' + bytes(range(65, 91)) * 40 + b'"}'
    data = make_zip({"grande.json": payload, "chico.json": b'{"ok": 1}'})
    result = extract_ok(data, "p.zip", limits=make_limits(max_archive_member_bytes=100))
    assert "- grande.json" in result.text
    assert '"ok": 1' in result.text
    assert "## grande.json" not in result.text


def test_encrypted_zip_member_is_reported_without_reading_content() -> None:
    raw = bytearray(make_zip({"secreto.json": b'{"clave": "oculta"}'}, zipfile.ZIP_STORED))
    central = raw.index(b"PK\x01\x02")
    raw[central + 8] |= 0x01  # bit 0 de general purpose flag = cifrado
    result = extract_ok(bytes(raw), "cifrado.zip")
    assert result.status == "metadata_only"
    assert result.metadata["encrypted_members"] == 1
    assert "[cifrado; contenido no extraido]" in result.text
    assert "oculta" not in result.text
    assert "1 miembro(s) cifrado(s)" in result.degraded_reason
    assert any("clave" in warning for warning in result.warnings)


def test_mixed_encrypted_and_plain_members_degrade_to_truncated() -> None:
    raw = bytearray(make_zip({"a.json": b'{"v": 1}', "b.json": b"{}"}, zipfile.ZIP_STORED))
    second = raw.index(b"PK\x01\x02", raw.index(b"PK\x01\x02") + 1)
    raw[second + 8] |= 0x01
    result = extract_ok(bytes(raw), "mixto.zip")
    assert result.status == "truncated"
    assert result.metadata["encrypted_members"] == 1
    assert '"v": 1' in result.text


def test_corrupt_zip_is_a_failed_result_not_an_exception() -> None:
    result = extract_ok(b"PK\x03\x04" + b"basura" * 10, "roto.zip")
    assert result.status == "failed"
    assert result.extractor == "archive"
    assert "BadZipFile" in result.degraded_reason


def test_tar_and_tgz_extract_safe_members() -> None:
    plain = extract_ok(make_tar({"a/x.json": b'{"t": 1}'}), "pack.tar")
    assert "- a/x.json (8 bytes)" in plain.text and '"t": 1' in plain.text
    compressed = extract_ok(make_tar({"y.json": b'{"z": 2}'}, mode="w:gz"), "pack.tgz")
    assert '"z": 2' in compressed.text
    assert compressed.metadata["members"] == 1


def test_tar_with_traversal_or_oversize_is_refused() -> None:
    assert extract_ok(make_tar({"../x.json": b"{}"}), "t.tar").status == "failed"
    big = make_tar({"a.bin": b"123456789012345678901234567890"})
    assert extract_ok(big, "t.tar", limits=make_limits(max_archive_member_bytes=5)).status == "failed"
    assert extract_ok(big, "t.tar", limits=make_limits(max_complex_file_bytes=100)).status == "failed"
    assert extract_ok(big, "t.tar", limits=make_limits(max_archive_members=0)).status == "failed"


def test_gzip_is_inflated_and_scanned_as_single_member() -> None:
    result = extract_ok(gzip.compress(b'{"g": 3}'), "datos.json.gz")
    assert result.extractor == "archive"
    assert result.metadata["members"] == 1
    assert "(8 bytes)" in result.text
    assert '"g": 3' not in result.text  # el miembro sintetico no tiene extension reconocible


def test_gzip_member_name_is_the_plain_synthetic_name_without_garbage_suffix() -> None:
    result = extract_ok(gzip.compress(b"hola"), "notas.txt.gz")
    assert "- contenido (4 bytes)" in result.text


def test_gzip_budgets_are_enforced() -> None:
    compressed = gzip.compress(b"A" * 5_000)
    over_input = extract_ok(compressed, "a.gz", limits=make_limits(max_complex_file_bytes=20))
    assert over_input.status == "failed"
    over_output = extract_ok(compressed, "a.gz", limits=make_limits(max_archive_uncompressed_bytes=1_000))
    assert over_output.status == "failed"
    assert extract_ok(b"\x1f\x8bnot-gzip", "a.gz").status == "failed"


def test_member_size_mismatch_and_expansion_budget_abort_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    members = [("a.json", 5, 5, lambda: b"{}", False)]
    monkeypatch.setattr(UniversalFileExtractor, "_archive_members", staticmethod(lambda *a, **k: members))
    with pytest.raises(ValueError, match="archive_member_size_mismatch"):
        extract(make_zip({"x": b"y"}), "p.zip")
    budget = [("a.json", 4, 4, lambda: b"{  }", False), ("b.json", 4, 4, lambda: b"{  }", False)]
    monkeypatch.setattr(UniversalFileExtractor, "_archive_members", staticmethod(lambda *a, **k: budget))
    with pytest.raises(ValueError, match="archive_uncompressed_budget"):
        extract(make_zip({"x": b"y"}), "p.zip", limits=make_limits(max_archive_uncompressed_bytes=6))


def test_unsafe_member_name_returned_by_a_backend_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    members = [("../escape.json", 2, 2, lambda: b"{}", False)]
    monkeypatch.setattr(UniversalFileExtractor, "_archive_members", staticmethod(lambda *a, **k: members))
    with pytest.raises(ValueError, match="archive_path_traversal"):
        extract(make_zip({"x": b"y"}), "p.zip")


def test_archive_listing_is_truncated_to_max_chars() -> None:
    data = make_zip({f"archivo-{i:03d}.bin": b"x" for i in range(40)})
    result = extract_ok(data, "m.zip", limits=make_limits(max_chars=100))
    assert result.status == "truncated"
    assert result.text.endswith("[contenido truncado]")


def test_cancellation_aborts_extraction_before_dispatch() -> None:
    event = threading.Event()
    event.set()
    with pytest.raises(FileExtractionCancelled):
        extract(b'{"a": 1}', "d.json", cancellation=event)


def test_cancellation_between_archive_members() -> None:
    event = threading.Event()

    def cancel_after_first(done: str, index: int, total: int) -> None:
        event.set()

    data = make_zip({"a.json": b"{}", "b.json": b"[]"})
    with pytest.raises(FileExtractionCancelled):
        # La cancelacion llega durante el primer miembro; el segundo ya no se procesa.
        UniversalFileExtractor().try_extract(
            io.BytesIO(data),
            display_name="p.zip",
            supplied_mime="",
            size_bytes=len(data),
            limits=make_limits(),
            cancellation=event,
            progress_callback=cancel_after_first,
        )


# --- 7z con py7zr simulado -------------------------------------------------


class FakeSevenZipInfo:
    def __init__(self, filename: str, uncompressed: int, compressed: int, is_directory: bool = False) -> None:
        self.filename = filename
        self.uncompressed = uncompressed
        self.compressed = compressed
        self.is_directory = is_directory


class FakeSevenZip:
    infos: list[FakeSevenZipInfo] = []
    contents: dict[str, bytes] = {}
    password = False
    closed = False

    def __init__(self, stream: object, mode: str = "r") -> None:
        assert mode == "r"

    def list(self) -> list[FakeSevenZipInfo]:
        return FakeSevenZip.infos

    def needs_password(self) -> bool:
        return FakeSevenZip.password

    def extractall(self, factory: ue._SevenZipMemoryFactory) -> None:
        for name, payload in FakeSevenZip.contents.items():
            factory.create(name).write(payload)

    def close(self) -> None:
        FakeSevenZip.closed = True


@pytest.fixture
def seven_zip(monkeypatch: pytest.MonkeyPatch) -> type[FakeSevenZip]:
    FakeSevenZip.infos = []
    FakeSevenZip.contents = {}
    FakeSevenZip.password = False
    FakeSevenZip.closed = False
    fake_modules(monkeypatch, py7zr=types.SimpleNamespace(SevenZipFile=FakeSevenZip))
    return FakeSevenZip


def test_7z_members_are_extracted_through_the_bounded_memory_factory(seven_zip: type[FakeSevenZip]) -> None:
    seven_zip.infos = [
        FakeSevenZipInfo("d", 0, 0, True),
        FakeSevenZipInfo("a.json", 8, 8),
        FakeSevenZipInfo("b.bin", 3, 3),
    ]
    seven_zip.contents = {"a.json": b'{"7": 1}', "b.bin": b"abc"}
    result = extract_ok(b"7z\xbc\xaf'\x1c" + b"\0" * 20, "a.7z")
    assert result.metadata["members"] == 2
    assert '"7": 1' in result.text
    assert "- b.bin (3 bytes)" in result.text
    assert seven_zip.closed


def test_7z_with_password_lists_names_only(seven_zip: type[FakeSevenZip]) -> None:
    seven_zip.password = True
    seven_zip.infos = [FakeSevenZipInfo("s.json", 8, 8)]
    result = extract_ok(b"7z\xbc\xaf'\x1c" + b"\0" * 20, "a.7z")
    assert result.status == "metadata_only"
    assert result.metadata["encrypted_members"] == 1
    assert "[cifrado" in result.text


def test_7z_member_over_member_budget_fails_closed_for_the_whole_archive(seven_zip: type[FakeSevenZip]) -> None:
    # A diferencia de zip/tar, el writer en memoria aborta al superar el limite por miembro.
    seven_zip.infos = [FakeSevenZipInfo("a.json", 8, 8)]
    seven_zip.contents = {"a.json": b'{"7": 1}'}
    result = extract_ok(b"7z\xbc\xaf'\x1c" + b"\0" * 20, "a.7z", limits=make_limits(max_archive_member_bytes=4))
    assert result.status == "failed"
    assert "inseguro" in result.degraded_reason
    assert seven_zip.closed


def test_7z_member_count_budget_and_closing(seven_zip: type[FakeSevenZip]) -> None:
    seven_zip.infos = [FakeSevenZipInfo(f"{i}.bin", 1, 1) for i in range(3)]
    result = extract_ok(b"7z\xbc\xaf'\x1c" + b"\0" * 20, "a.7z", limits=make_limits(max_archive_members=2))
    assert result.status == "failed"
    assert seven_zip.closed


def test_7z_without_py7zr_reports_unavailable_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_modules(monkeypatch)
    result = extract_ok(b"7z\xbc\xaf'\x1c" + b"\0" * 20, "a.7z")
    assert result.status == "failed"
    assert "ValueError" in result.degraded_reason


def test_sevenzip_memory_factory_enforces_member_budget() -> None:
    factory = ue._SevenZipMemoryFactory(max_member_bytes=6, max_total_bytes=100)
    buffer = factory.create("a.bin")
    assert buffer.write(b"abcd") == 4
    assert buffer.size() == 4
    buffer.seek(0)
    assert buffer.read(2) == b"ab"
    assert buffer.read() == b"cd"
    assert buffer.read() == b""
    assert buffer.getvalue() == b"abcd"
    with pytest.raises(ValueError, match="archive_member_budget"):
        buffer.write(b"efg")  # 7 > 6 por miembro
    with pytest.raises(ValueError, match="archive_path_traversal"):
        factory.create("../out")


def test_sevenzip_memory_factory_enforces_global_budget_across_members() -> None:
    factory = ue._SevenZipMemoryFactory(max_member_bytes=100, max_total_bytes=10)
    factory.create("a.bin").write(b"123456")
    factory.create("b.bin").write(b"1234")  # exactamente 10
    with pytest.raises(ValueError, match="archive_uncompressed_budget"):
        factory.create("c.bin").write(b"x")
    factory.reserve(0)  # reservar nada nunca falla


def test_sevenzip_buffer_seek_semantics_and_sparse_writes() -> None:
    factory = ue._SevenZipMemoryFactory(max_member_bytes=100, max_total_bytes=100)
    buffer = factory.create("a")
    buffer.write(b"hello")
    assert buffer.seek(-2, 2) == 3
    assert buffer.seek(1, 1) == 4
    with pytest.raises(ValueError, match="archive_seek_negative"):
        buffer.seek(-1)
    with pytest.raises(ValueError, match="archive_seek_whence"):
        buffer.seek(0, 9)
    buffer.seek(8)
    buffer.write(b"X")
    assert buffer.getvalue() == b"hello\0\0\0X"
    assert buffer.flush() is None
    discard = ue._SevenZipMemoryBuffer(factory, keep=False)
    discard.write(b"zzz")
    assert discard.getvalue() == b"" and discard.read() == b"" and discard.size() == 3


def test_validate_archive_totals_rules() -> None:
    limits = make_limits()
    ue._validate_archive_totals([("a", 10, 10, None, False)], limits)
    with pytest.raises(ValueError, match="archive_member_invalid"):
        ue._validate_archive_totals([("a", -1, 1, None, False)], limits)
    with pytest.raises(ValueError, match="archive_member_invalid"):
        ue._validate_archive_totals([("../a", 1, 1, None, False)], limits)
    with pytest.raises(ValueError, match="archive_ratio_budget"):
        ue._validate_archive_totals([("a", 5, 0, None, False)], limits)
    with pytest.raises(ValueError, match="archive_ratio_budget"):
        ue._validate_archive_totals([("a", 201, 1, None, False)], limits)
    ue._validate_archive_totals([("a", 200, 1, None, False)], limits)
    ue._validate_archive_totals([("empty", 0, 0, None, False)], limits)


# --- correo ----------------------------------------------------------------


def make_email(subject: str = "Asunto", body: str = "cuerpo del mensaje", attachment: bool = False) -> EmailMessage:
    message = EmailMessage()
    message["From"] = "ana@example.com"
    message["To"] = "luis@example.com"
    message["Date"] = "Mon, 01 Jan 2024 10:00:00 +0000"
    message["Subject"] = subject
    message.set_content(body)
    if attachment:
        message.add_attachment(b"binario", maintype="application", subtype="octet-stream", filename="a.bin")
    return message


def test_eml_renders_headers_body_and_counts_attachments() -> None:
    result = extract_ok(make_email(attachment=True).as_bytes(), "m.eml")
    assert result.extractor == "email"
    assert result.text.startswith("## Mensaje 1\nDe: ana@example.com\nPara: luis@example.com\n")
    assert "Asunto: Asunto" in result.text
    assert "cuerpo del mensaje" in result.text
    assert "binario" not in result.text
    assert result.metadata["messages"] == 1
    assert result.metadata["embedded_attachments"] == 1
    assert "no se ejecutan" in result.warnings[0]


def test_mbox_splits_on_from_lines_and_limits_messages() -> None:
    first = make_email("Uno", "primero").as_bytes()
    second = make_email("Dos", "segundo").as_bytes()
    third = make_email("Tres", "tercero").as_bytes()
    mbox = b"".join(b"From x@y Mon Jan 1 00:00:00 2024\n" + item + b"\n" for item in (first, second, third))
    full = extract_ok(mbox, "buzon.mbox")
    assert full.extractor == "mailbox"
    assert full.metadata["messages"] == 3
    assert "## Mensaje 3" in full.text and "tercero" in full.text
    limited = extract_ok(mbox, "buzon.mbx", limits=make_limits(max_mail_messages=2))
    assert limited.metadata["messages"] == 2
    assert "tercero" not in limited.text


def test_email_falls_back_to_raw_decode_for_unknown_charset() -> None:
    raw = (
        b"From: a@b.c\r\nSubject: s\r\nContent-Type: text/plain; charset=x-desconocido\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n\r\ncontenido \xc3\xa1\r\n"
    )
    result = extract_ok(raw, "raro.eml")
    assert "contenido" in result.text


def test_email_text_is_truncated() -> None:
    result = extract_ok(make_email(body="x" * 500).as_bytes(), "m.eml", limits=make_limits(max_chars=80))
    assert result.status == "truncated"


# --- epub / odf ------------------------------------------------------------


def test_epub_concatenates_visible_chapters_in_name_order() -> None:
    data = make_zip(
        {
            "mimetype": b"application/epub+zip",
            "META-INF/container.xml": b"<container/>",
            "OEBPS/ch2.xhtml": b"<html><body><p>segundo</p></body></html>",
            "OEBPS/ch1.html": b"<html><body><p>primero</p><script>x()</script></body></html>",
            "OEBPS/style.css": b"p{}",
        }
    )
    detected, result = extract(data, "libro.epub")
    assert detected.family == "ebook"
    assert result is not None
    assert result.extractor == "epub"
    assert result.text == "primero\n\nsegundo"
    assert result.metadata["chapters"] == 2
    assert result.metadata["expanded_bytes"] == len(b"<html><body><p>segundo</p></body></html>") + len(
        b"<html><body><p>primero</p><script>x()</script></body></html>"
    )


def test_epub_skips_unsafe_and_oversized_chapters() -> None:
    data = make_zip(
        {
            "META-INF/container.xml": b"<c/>",
            "../fuera.xhtml": b"<p>peligro</p>",
            "grande.xhtml": b"<p>" + b"g" * 500 + b"</p>",
            "ok.xhtml": b"<p>bien</p>",
        }
    )
    result = extract_ok(data, "l.epub", limits=make_limits(max_archive_member_bytes=100))
    assert result.text == "bien"


def test_epub_budgets_and_corruption_are_failed_results() -> None:
    many = make_zip({"META-INF/container.xml": b"<c/>", **{f"c{i}.xhtml": b"<p>x</p>" for i in range(4)}})
    assert extract_ok(many, "l.epub", limits=make_limits(max_archive_members=3)).status == "failed"
    pages = make_zip({"META-INF/container.xml": b"<c/>", "a.xhtml": b"<p>" + b"z" * 400 + b"</p>"})
    over = extract_ok(pages, "l.epub", limits=make_limits(max_archive_uncompressed_bytes=100))
    assert over.status == "failed" and "EPUB invalido" in over.degraded_reason
    corrupt = ue.UniversalFileExtractor._epub(io.BytesIO(b"no zip"), "application/epub+zip", make_limits(), {}, None)
    assert corrupt.status == "failed"
    assert "BadZipFile" in corrupt.degraded_reason


def odf_zip(content: bytes) -> bytes:
    return make_zip({"content.xml": content, "META-INF/manifest.xml": b"<m/>", "mimetype": b"x"})


@pytest.mark.parametrize(
    ("name", "extractor"),
    [("a.odt", "odf_text"), ("a.ods", "odf_sheet"), ("a.odp", "odf_presentation")],
)
def test_odf_extractor_name_follows_suffix(name: str, extractor: str) -> None:
    result = extract_ok(odf_zip(b"<doc><p>uno</p><p> dos </p></doc>"), name)
    assert result.extractor == extractor
    assert result.text == "uno\ndos"
    assert result.metadata["elements"] == 3
    assert "no reproduce formato" in result.warnings[0]


def test_odf_failures_are_reported_not_raised() -> None:
    no_content = make_zip({"META-INF/manifest.xml": b"<m/>", "content.xml.bak": b"x"})
    missing = ue.UniversalFileExtractor._odf(io.BytesIO(no_content), ".odt", "application/zip", make_limits(), {}, None)
    assert missing.status == "failed" and "KeyError" in missing.degraded_reason
    broken_xml = extract_ok(odf_zip(b"<doc><p></doc>"), "a.odt")
    assert broken_xml.status == "failed" and "ParseError" in broken_xml.degraded_reason
    oversized = extract_ok(
        odf_zip(b"<d>" + b"a" * 300 + b"</d>"), "a.odt", limits=make_limits(max_archive_member_bytes=100)
    )
    assert oversized.status == "failed"


def test_odf_cancellation_is_checked_before_parsing() -> None:
    event = threading.Event()
    stream = io.BytesIO(odf_zip(b"<d>x</d>"))
    event.set()
    with pytest.raises(FileExtractionCancelled):
        ue.UniversalFileExtractor._odf(stream, ".odt", "application/zip", make_limits(), {}, event)


# --- SQLite ----------------------------------------------------------------


@pytest.fixture
def sqlite_payload(tmp_path: Path) -> bytes:
    path = tmp_path / "example.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE personas (id INTEGER, nombre TEXT)")
        connection.executemany("INSERT INTO personas VALUES (?, ?)", [(1, "Ana"), (2, "Luis")])
        connection.execute('CREATE TABLE "raro""nombre" (x)')
        connection.execute('INSERT INTO "raro""nombre" VALUES (\'v\')')
        connection.execute("CREATE VIEW vista AS SELECT nombre FROM personas")
    return path.read_bytes()


def assert_sqlite_metadata_only(result: ue.UniversalExtraction) -> None:
    assert result.extractor == "sqlite"
    assert result.status == "metadata_only"
    assert "inspeccion SQLite en memoria" in result.degraded_reason
    assert "Muestra" not in result.text


def test_sqlite_lists_schema_and_samples_rows_read_only(sqlite_payload: bytes) -> None:
    result = extract_ok(sqlite_payload, "datos.sqlite")
    if not hasattr(sqlite3.Connection, "deserialize"):
        assert_sqlite_metadata_only(result)
        return
    assert result.extractor == "sqlite"
    assert "## table: personas\nCREATE TABLE personas" in result.text
    assert 'Muestra: [[1, "Ana"], [2, "Luis"]]' in result.text
    assert "## view: vista" in result.text
    assert 'raro""nombre' in result.text
    assert 'Muestra: [["v"]]' in result.text
    assert result.metadata["tables"] == 2
    assert result.metadata["views"] == 1
    assert "read-only" in result.warnings[0]


def test_sqlite_table_limit_applies_to_listing(sqlite_payload: bytes) -> None:
    result = extract_ok(sqlite_payload, "d.db", limits=make_limits(max_database_tables=1))
    if not hasattr(sqlite3.Connection, "deserialize"):
        assert_sqlite_metadata_only(result)
        return
    assert result.metadata["tables"] + result.metadata["views"] == 1  # type: ignore[operator]


def test_sqlite_over_declared_size_budget_is_metadata_only(sqlite_payload: bytes) -> None:
    limits = make_limits(max_complex_file_bytes=len(sqlite_payload) - 1)
    result = extract_ok(sqlite_payload, "d.sqlite", limits=limits)
    assert result.status == "metadata_only"
    assert "presupuesto" in result.degraded_reason


def test_corrupt_sqlite_is_failed() -> None:
    result = extract_ok(b"SQLite format 3\x00" + b"\xff" * 200, "d.sqlite")
    if not hasattr(sqlite3.Connection, "deserialize"):
        assert_sqlite_metadata_only(result)
        return
    assert result.status == "failed"
    assert "SQLite invalido" in result.degraded_reason


def test_sqlite_without_deserialize_support_degrades(monkeypatch: pytest.MonkeyPatch, sqlite_payload: bytes) -> None:
    class NoDeserialize:
        def close(self) -> None:
            pass

    monkeypatch.setattr(
        ue, "sqlite3", types.SimpleNamespace(connect=lambda _: NoDeserialize(), DatabaseError=sqlite3.DatabaseError)
    )
    result = extract_ok(sqlite_payload, "d.sqlite")
    assert_sqlite_metadata_only(result)


def test_sqlite_sampling_error_on_a_table_is_tolerated(monkeypatch: pytest.MonkeyPatch, sqlite_payload: bytes) -> None:
    real_connect = sqlite3.connect

    class Proxy:
        def __init__(self) -> None:
            self._inner = real_connect(":memory:")

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

        def execute(self, sql: str, *args: object) -> object:
            if sql.startswith("SELECT * FROM"):
                raise sqlite3.DatabaseError("boom")
            return self._inner.execute(sql, *args)

    monkeypatch.setattr(
        ue, "sqlite3", types.SimpleNamespace(connect=lambda _: Proxy(), DatabaseError=sqlite3.DatabaseError)
    )
    result = extract_ok(sqlite_payload, "d.sqlite")
    if not hasattr(sqlite3.Connection, "deserialize"):
        assert_sqlite_metadata_only(result)
        return
    assert "## table: personas" in result.text
    assert "Muestra" not in result.text


# --- cientificos con backends simulados -----------------------------------


def test_scientific_backend_missing_degrades_to_metadata_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_modules(monkeypatch)
    for name in ("a.h5", "a.parquet", "a.nc"):
        result = extract_ok(b"\0" * 64, name)
        assert result.extractor == "scientific_metadata"
        assert result.status == "metadata_only"
        assert "ImportError" in result.degraded_reason


def test_hdf5_lists_object_names_up_to_a_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeFile:
        def __init__(self, buffer: io.BytesIO, mode: str) -> None:
            assert mode == "r" and buffer.read() == b"HDFDATA"

        def __enter__(self) -> FakeFile:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def visit(self, callback: Any) -> None:
            for index in range(2_500):
                callback(f"grupo/ds{index}")

    fake_modules(monkeypatch, h5py=types.SimpleNamespace(File=FakeFile))
    result = extract_ok(b"HDFDATA", "m.hdf5", limits=make_limits(max_chars=1_000_000))
    assert result.extractor == "hdf5"
    assert result.metadata["datasets"] == 2_000
    assert result.text.startswith("Objetos HDF5:\n- grupo/ds0")


def test_parquet_reports_schema_and_first_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeTable:
        num_rows = 100
        num_columns = 2
        schema = "id: int64\nnombre: string"

        def slice(self, start: int, length: int) -> FakeTable:
            assert (start, length) == (0, 20)
            return self

        def to_pydict(self) -> dict[str, list[object]]:
            return {"id": [1], "nombre": ["Ana"]}

    parquet = types.SimpleNamespace(read_table=lambda reader: FakeTable())
    pyarrow = types.SimpleNamespace(BufferReader=lambda payload: ("reader", payload))
    fake_modules(monkeypatch, **{"pyarrow.parquet": parquet, "pyarrow": pyarrow})
    result = extract_ok(b"PAR1....", "t.parquet")
    assert result.extractor == "parquet"
    assert (result.metadata["records"], result.metadata["columns"]) == (100, 2)
    assert "id: int64" in result.text and "'nombre': ['Ana']" in result.text


def test_netcdf_reports_dimensions_and_variables_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []

    class FakeDataset:
        dimensions = {"time": [0, 1, 2], "lat": [0, 1]}
        variables = {"temp": types.SimpleNamespace(dimensions=("time", "lat"), shape=(3, 2), dtype="float32")}

        def __init__(self, name: str, mode: str, memory: bytes) -> None:
            assert (name, mode, memory) == ("inmemory.nc", "r", b"CDF\x01data")

        def close(self) -> None:
            closed.append(True)

    fake_modules(monkeypatch, netCDF4=types.SimpleNamespace(Dataset=FakeDataset))
    result = extract_ok(b"CDF\x01data", "clima.nc")
    assert result.extractor == "netcdf"
    assert closed == [True]
    payload = json.loads(result.text)
    assert payload["dimensions"] == {"time": 3, "lat": 2}
    assert payload["variables"] == [
        {"name": "temp", "dimensions": ["time", "lat"], "shape": [3, 2], "dtype": "float32"}
    ]
    assert (result.metadata["dimensions"], result.metadata["variables"]) == (2, 1)


def test_backend_runtime_errors_degrade_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    class Exploding:
        def File(self, *args: object) -> None:
            raise OSError("archivo corrupto")

    fake_modules(monkeypatch, h5py=Exploding())
    result = extract_ok(b"HDF", "m.h5")
    assert result.status == "metadata_only"
    assert "OSError" in result.degraded_reason


def test_preload_does_nothing_outside_frozen_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(ue.sys, "frozen", raising=False)
    assert ue.preload_frozen_scientific_backends() == ()


def test_preload_in_frozen_build_isolates_broken_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue.sys, "frozen", True, raising=False)
    fake_modules(monkeypatch, h5py=object(), netCDF4=OSError("dll"), rasterio=object())
    assert ue.preload_frozen_scientific_backends() == ("h5py", "rasterio")


# --- media -----------------------------------------------------------------


def make_wav(frames: int = 8000, rate: int = 8000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\0\0" * frames * channels)
    return buffer.getvalue()


def no_media_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue, "shutil", types.SimpleNamespace(which=lambda name: None))
    fake_modules(monkeypatch)


def test_wav_metadata_comes_from_the_header_without_any_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    no_media_backends(monkeypatch)
    result = extract_ok(make_wav(frames=12000, rate=8000, channels=2), "voz.wav")
    assert result.extractor == "audio_metadata"
    assert result.status == "metadata_only"
    assert result.metadata["channels"] == 2
    assert result.metadata["sample_rate"] == 8000
    assert result.metadata["duration_seconds"] == 1.5
    assert "Transcripcion local no configurada" in result.degraded_reason
    assert result.warnings == ("No hay ffprobe/PyAV disponible para metadata avanzada.",)
    assert "channels: 2" in result.text


def test_truncated_wav_header_is_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    no_media_backends(monkeypatch)
    result = extract_ok(b"RIFF\x00\x00\x00\x00WAVEfmt junk", "roto.wav")
    assert "channels" not in result.metadata
    assert result.extractor == "audio_metadata"


def test_media_over_budget_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    no_media_backends(monkeypatch)
    result = extract_ok(b"OggS" + b"\0" * 100, "a.ogg", limits=make_limits(max_complex_file_bytes=50))
    assert result.degraded_reason == "Media excede el presupuesto local de analisis."
    assert result.extractor == "audio_metadata"


def test_ffprobe_is_invoked_with_bounded_arguments_and_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    probe = {
        "format": {"duration": "12.3456", "format_name": "matroska"},
        "streams": [{"codec_type": "audio"}, {"codec_type": "video", "width": 640, "height": 480}],
    }

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(probe).encode(), stderr=b"")

    monkeypatch.setattr(
        ue,
        "shutil",
        types.SimpleNamespace(which=lambda name: "/usr/bin/ffprobe" if name == "ffprobe" else None),
    )
    monkeypatch.setattr(ue, "subprocess", types.SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired))
    payload = b"\x1aE\xdf\xa3" + b"video"
    result = extract_ok(payload, "clip.mkv", limits=make_limits(media_probe_timeout_seconds=7))
    command, kwargs = calls[0]
    assert command[0] == "/usr/bin/ffprobe"
    assert command[-2:] == ["json", "pipe:0"] or command[-1] == "pipe:0"
    assert "-v" in command and "error" in command
    assert kwargs["input"] == payload
    assert kwargs["timeout"] == 7
    assert kwargs["check"] is False
    assert kwargs["capture_output"] is True
    assert result.extractor == "video_metadata"
    assert result.metadata["duration_seconds"] == 12.346
    assert result.metadata["streams"] == 2
    assert (result.metadata["width"], result.metadata["height"]) == (640, 480)
    assert "Analisis de frames/transcripcion no configurados" in result.degraded_reason
    assert result.warnings == ()


def test_ffprobe_failures_become_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue, "shutil", types.SimpleNamespace(which=lambda name: "ffprobe"))

    def timeout(command: list[str], **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(ue, "subprocess", types.SimpleNamespace(run=timeout, TimeoutExpired=subprocess.TimeoutExpired))
    result = extract_ok(b"fLaC....", "a.flac")
    assert result.warnings == ("ffprobe no pudo completar la inspeccion acotada.",)

    def garbage(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, 0, stdout=b"not json", stderr=b"")

    monkeypatch.setattr(ue, "subprocess", types.SimpleNamespace(run=garbage, TimeoutExpired=subprocess.TimeoutExpired))
    assert extract_ok(b"fLaC....", "a.flac").warnings == ("ffprobe no pudo completar la inspeccion acotada.",)


def test_ffprobe_nonzero_exit_yields_empty_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ue, "shutil", types.SimpleNamespace(which=lambda name: "ffprobe"))
    failed = lambda command, **kw: subprocess.CompletedProcess(command, 1, stdout=b"", stderr=b"x")  # noqa: E731
    monkeypatch.setattr(ue, "subprocess", types.SimpleNamespace(run=failed, TimeoutExpired=subprocess.TimeoutExpired))
    result = extract_ok(b"fLaC....", "a.flac")
    assert result.metadata["streams"] == 0
    assert "duration_seconds" not in result.metadata


def test_pyav_fallback_reads_duration_and_video_size(monkeypatch: pytest.MonkeyPatch) -> None:
    class Container:
        streams = [types.SimpleNamespace(type="audio"), types.SimpleNamespace(type="video", width=320, height=200)]
        duration = 2_500_000

        def __enter__(self) -> Container:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(ue, "shutil", types.SimpleNamespace(which=lambda name: None))
    fake_modules(monkeypatch, av=types.SimpleNamespace(open=lambda buffer, mode: Container()))
    result = extract_ok(b"\x00\x00\x00\x18ftypmp42", "v.mp4")
    assert result.metadata["duration_seconds"] == 2.5
    assert result.metadata["streams"] == 2
    assert (result.metadata["width"], result.metadata["height"]) == (320, 200)
    assert result.warnings == ()


# --- Office legacy ---------------------------------------------------------


def test_legacy_office_lists_ole_streams_without_claiming_semantic_text(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeOle:
        def __init__(self, buffer: io.BytesIO) -> None:
            assert buffer.read(4) == b"\xd0\xcf\x11\xe0"

        def __enter__(self) -> FakeOle:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def listdir(self, streams: bool, storages: bool) -> list[list[str]]:
            assert streams and not storages
            return [["WordDocument"], ["ObjectPool", "1"]]

    fake_modules(monkeypatch, olefile=types.SimpleNamespace(OleFileIO=FakeOle))
    result = extract_ok(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 32, "viejo.doc")
    assert result.extractor == "legacy_office_structure"
    assert result.status == "metadata_only"
    assert result.text == "Streams OLE validados:\n- WordDocument\n- ObjectPool/1"
    assert result.metadata["streams"] == 2
    assert "no se afirma texto semantico" in result.degraded_reason


def test_legacy_office_without_olefile_or_with_bad_container(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_modules(monkeypatch)
    missing = extract_ok(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 8, "viejo.xls")
    assert missing.extractor == "legacy_office_metadata"
    assert missing.status == "metadata_only"
    assert "ImportError" in missing.degraded_reason

    class Broken:
        def OleFileIO(self, buffer: object) -> None:
            raise OSError("not an OLE2 structured storage file")

    fake_modules(monkeypatch, olefile=Broken())
    assert "OSError" in extract_ok(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "viejo.ppt").degraded_reason


# --- binarios estaticos ----------------------------------------------------


def make_pe(valid: bool) -> bytes:
    header = bytearray(b"MZ" + b"\0" * 0x3E)
    struct.pack_into("<I", header, 0x3C, 0x80)
    body = bytes(header) + b"\0" * (0x80 - len(header)) + (b"PE\0\0" if valid else b"XXXX") + b"\0" * 16
    return body


def test_pe_header_is_validated_from_the_dos_stub_pointer() -> None:
    good = extract_ok(make_pe(True), "app.exe")
    assert good.extractor == "static_binary_metadata"
    assert good.status == "metadata_only"
    assert good.metadata["pe_header"] is True
    assert good.text.splitlines()[:4] == [
        "Familia: executable",
        "Firma: pe-dos",
        f"Tamano: {len(make_pe(True))} bytes",
        "Extension declarada: .exe",
    ]
    assert "nunca se ejecuta" in good.degraded_reason
    assert extract_ok(make_pe(False), "app.exe").metadata["pe_header"] is False


def test_pe_pointer_past_end_of_payload_is_not_a_pe() -> None:
    header = bytearray(b"MZ" + b"\0" * 0x3E)
    struct.pack_into("<I", header, 0x3C, 0xFFFF)
    assert extract_ok(bytes(header), "x.dll").metadata["pe_header"] is False


def test_elf_class_and_endianness_are_reported() -> None:
    result = extract_ok(b"\x7fELF\x02\x01\x01" + b"\0" * 20, "lib.so")
    assert (result.metadata["elf_class"], result.metadata["endianness"]) == (2, 1)


def test_obj_mesh_counts_vertices_and_faces() -> None:
    mesh = b"# malla\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvn 0 0 1\nf 1 2 3\n"
    result = extract_ok(mesh, "triangulo.obj")
    assert (result.metadata["vertices"], result.metadata["faces"]) == (3, 1)
    assert "Vertices: 3" in result.text and "Caras: 1" in result.text


def test_font_and_no_extension_static_binary_reports_placeholder() -> None:
    result = extract_ok(b"OTTO" + b"\0" * 16, "fuente")
    assert result.extractor == "static_binary_metadata"
    assert "Extension declarada: (ninguna)" in result.text


def test_unknown_and_plain_text_formats_are_left_to_other_extractors() -> None:
    assert extract(b"hola", "nota.txt")[1] is None
    assert extract(PNG, "foto.png")[1] is None
    assert extract(b"%PDF-1.4", "doc.pdf")[1] is None


# --- helpers ---------------------------------------------------------------


def test_bound_only_truncates_past_the_limit() -> None:
    assert ue._bound("abc", 3) == ("abc", False)
    assert ue._bound("abcd", 3) == ("abc\n\n[contenido truncado]", True)


def test_bounded_read_rewinds_and_rejects_oversized_input() -> None:
    stream = io.BytesIO(b"0123456789")
    stream.seek(7)
    assert ue._bounded_read(stream, 10) == b"0123456789"
    with pytest.raises(ValueError, match="input_budget"):
        ue._bounded_read(stream, 9)


def test_metadata_result_renders_key_value_lines() -> None:
    result = ue._metadata_result("text/x", "ext", {"a": 1, "b": "dos"}, "razon", warnings=("w",))
    assert result.text == "a: 1\nb: dos"
    assert (result.status, result.degraded_reason, result.warnings) == ("metadata_only", "razon", ("w",))


def test_cancel_helper_is_silent_without_a_set_event() -> None:
    ue._cancel(None)
    ue._cancel(threading.Event())
    event = threading.Event()
    event.set()
    with pytest.raises(FileExtractionCancelled, match="cancelada"):
        ue._cancel(event)


def test_factory_requires_the_universal_extraction_extra() -> None:
    verified: list[str] = []

    class Manager:
        def verify(self, extra_id: str) -> str:
            verified.append(extra_id)
            return "ok"

    assert isinstance(ue.create_universal_file_extractor(Manager()), UniversalFileExtractor)
    assert verified == ["universal-extraction"]
