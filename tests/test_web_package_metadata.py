"""Bloque 3d: package_metadata_lookup — nombres hostiles, URLs fijas y resumen compacto (sin red)."""

from __future__ import annotations

import json

import pytest

from nexo.web_content import FetchResponse
from nexo.web_package_metadata import InvalidPackageRequest, package_url, summarize_package

PYPI_JSON = {
    "info": {
        "name": "requests",
        "version": "2.32.3",
        "summary": "Python HTTP for Humans.",
        "requires_python": ">=3.8",
        "license": "Apache-2.0\nlarga descripcion que no cabe",
        "requires_dist": [f"dep{i}>=1" for i in range(30)],
        "project_urls": {
            "Documentation": "https://requests.readthedocs.io",
            "Source": "https://github.com/psf/requests",
        },
        "description": "# README ENORME " * 500,
        "yanked": False,
    },
    "releases": {"1.0": [{"filename": "x"}] * 50},
    "urls": [{"upload_time_iso_8601": "2024-05-29T15:37:47.000000Z"}],
}
NPM_JSON = {
    "name": "left-pad",
    "version": "1.3.0",
    "description": "String left pad",
    "license": "WTFPL",
    "engines": {"node": ">=8"},
    "dependencies": {"a": "^1.0.0", "b": "~2.1.0"},
    "homepage": "https://github.com/stevemao/left-pad#readme",
    "repository": {"type": "git", "url": "git+https://github.com/stevemao/left-pad.git"},
    "deprecated": "usa String.prototype.padStart",
}


# ───────────────────────── URLs y nombres ─────────────────────────


def test_pypi_construye_la_url_fija() -> None:
    assert package_url("requests", "pypi") == "https://pypi.org/pypi/requests/json"
    assert package_url(" Flask-Login ", " PyPI ") == "https://pypi.org/pypi/Flask-Login/json"
    assert package_url("requests", "pypi", "2.32.3") == "https://pypi.org/pypi/requests/2.32.3/json"


def test_npm_construye_la_url_fija_y_codifica_el_alcance() -> None:
    assert package_url("left-pad", "npm") == "https://registry.npmjs.org/left-pad/latest"
    assert package_url("@types/node", "npm") == "https://registry.npmjs.org/@types%2Fnode/latest"
    assert package_url("left-pad", "npm", "1.3.0") == "https://registry.npmjs.org/left-pad/1.3.0"


@pytest.mark.parametrize(
    "nombre",
    [
        "",
        " ",
        "../etc/passwd",
        "a..b",
        "req?x=1",
        "req#frag",
        "a b",
        "a/b",
        "a\\b",
        "req\nuests",
        "@scope",
        "http://evil.example/x",
        "x" * 215,
        "-requests",
        "requests;rm",
        "req%2e%2e",
    ],
)
def test_pypi_rechaza_nombres_hostiles(nombre: str) -> None:
    with pytest.raises(InvalidPackageRequest):
        package_url(nombre, "pypi")


@pytest.mark.parametrize(
    "nombre",
    [
        "",
        "../x",
        "a b",
        "@/x",
        "@scope/",
        "@scope/a/b",
        "a/b",
        "x?y",
        "@sc ope/x",
        "a" * 215,
        "evil.example/x",
        "@@a/b",
    ],
)
def test_npm_rechaza_nombres_hostiles(nombre: str) -> None:
    with pytest.raises(InvalidPackageRequest):
        package_url(nombre, "npm")


@pytest.mark.parametrize("ecosistema", ["", "cargo", "maven", "pypi/../x", "PYPI.org"])
def test_rechaza_ecosistemas_no_soportados(ecosistema: str) -> None:
    with pytest.raises(InvalidPackageRequest, match="ecosystem"):
        package_url("requests", ecosistema)


@pytest.mark.parametrize("version", ["../1", "1 0", "1/2", "1?x", "-1", "v" * 65, "1\n2"])
def test_rechaza_versiones_hostiles(version: str) -> None:
    with pytest.raises(InvalidPackageRequest, match="version"):
        package_url("requests", "pypi", version)


def test_el_mensaje_de_error_no_repite_el_valor_hostil() -> None:
    with pytest.raises(InvalidPackageRequest) as excinfo:
        package_url("../../etc/passwd", "pypi")

    assert "passwd" not in str(excinfo.value)


# ───────────────────────── resumen ─────────────────────────


def test_resumen_de_pypi_es_compacto_y_sin_readme() -> None:
    rendered = summarize_package(FetchResponse(json.dumps(PYPI_JSON)), url="https://pypi.org/pypi/requests/json")

    text = rendered.text
    assert rendered.title == "Paquete PyPI: requests 2.32.3"
    assert "Resumen: Python HTTP for Humans." in text
    assert "Requiere Python: >=3.8" in text
    assert "Licencia: Apache-2.0" in text and "larga descripcion" not in text
    assert "Publicado: 2024-05-29T15:37:47.000000Z" in text
    assert "Dependencias (30): dep0>=1" in text and "(+5)" in text and "dep24>=1" in text and "dep25>=1" not in text
    assert "Paginas: Documentation https://requests.readthedocs.io, Source https://github.com/psf/requests" in text
    assert "README ENORME" not in text and len(text) < 1500


def test_resumen_de_pypi_avisa_si_la_release_esta_retirada() -> None:
    payload = {**PYPI_JSON, "info": {**PYPI_JSON["info"], "yanked": True, "yanked_reason": "rota"}}

    text = summarize_package(FetchResponse(json.dumps(payload)), url="https://pypi.org/pypi/requests/json").text

    assert "RETIRADA (yanked): rota" in text


def test_resumen_de_npm() -> None:
    rendered = summarize_package(FetchResponse(json.dumps(NPM_JSON)), url="https://registry.npmjs.org/left-pad/latest")

    assert rendered.title == "Paquete npm: left-pad 1.3.0"
    assert "Requiere: node >=8" in rendered.text
    assert "Licencia: WTFPL" in rendered.text
    assert "DEPRECADO: usa String.prototype.padStart" in rendered.text
    assert "Dependencias (2): a@^1.0.0, b@~2.1.0" in rendered.text
    assert "Repo git+https://github.com/stevemao/left-pad.git" in rendered.text


@pytest.mark.parametrize("cuerpo", ["<html>404</html>", "[]", '"texto"', "{}", '{"info": 3}'])
def test_respuestas_que_no_son_metadatos_dan_error(cuerpo: str) -> None:
    with pytest.raises(ValueError):
        summarize_package(FetchResponse(cuerpo), url="https://pypi.org/pypi/requests/json")
