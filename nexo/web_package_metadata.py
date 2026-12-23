"""package_metadata_lookup (bloque 3d): nombres validados, URLs fijas y un resumen compacto.

El modelo solo aporta ``package``, ``ecosystem`` y, opcionalmente, ``version``. La URL
la construye este modulo a partir de un nombre estrictamente validado y de dos hosts
fijos (PyPI y el registro de npm): ni una URL ni un fragmento de ella llegan del modelo.
El resumen sale del JSON del registro; ``info.description`` (el README completo) y el
historial de versiones se descartan.
"""

from __future__ import annotations

import json
import re
import urllib.parse

from nexo.web_content import FetchResponse, RenderedContent

ECOSYSTEMS = ("pypi", "npm")
# El JSON de PyPI sin version trae todas las releases: puede pesar varios MB.
PACKAGE_FETCH_MAX_CHARS = 5_000_000
_MAX_DEPENDENCIES = 25
_MAX_FIELD_CHARS = 240
_PYPI_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,213}$")
_NPM_NAME_RE = re.compile(r"^(?:@[A-Za-z0-9~][A-Za-z0-9._~-]*/)?[A-Za-z0-9~][A-Za-z0-9._~-]*$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+!-]{0,63}$")


class InvalidPackageRequest(ValueError):
    """Nombre, ecosistema o version fuera de lo admitido; el mensaje no contiene el valor."""


def package_url(package: str, ecosystem: str, version: str = "") -> str:
    """URL fija del registro para ``package``; ``InvalidPackageRequest`` si algo no valida."""
    name = str(package or "").strip()
    kind = str(ecosystem or "").strip().lower()
    wanted = str(version or "").strip()
    if kind not in ECOSYSTEMS:
        raise InvalidPackageRequest("ecosystem debe ser pypi o npm")
    if wanted and not _VERSION_RE.match(wanted):
        raise InvalidPackageRequest("version invalida")
    if ".." in name:
        raise InvalidPackageRequest("nombre de paquete invalido")
    if kind == "pypi":
        if not _PYPI_NAME_RE.match(name):
            raise InvalidPackageRequest("nombre de paquete invalido para PyPI")
        suffix = f"/{urllib.parse.quote(wanted, safe='')}/json" if wanted else "/json"
        return f"https://pypi.org/pypi/{urllib.parse.quote(name, safe='')}{suffix}"
    if len(name) > 214 or not _NPM_NAME_RE.match(name):
        raise InvalidPackageRequest("nombre de paquete invalido para npm")
    # El alcance se codifica (@scope%2Fname), como espera el registro.
    return f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}/{urllib.parse.quote(wanted or 'latest', safe='')}"


def summarize_package(response: FetchResponse, *, url: str = "") -> RenderedContent:
    """Resumen compacto (version, requisitos, licencia, dependencias, paginas, fecha)."""
    try:
        payload = json.loads(response.text)
    except ValueError as exc:
        raise ValueError("el registro no devolvio JSON valido") from exc
    if not isinstance(payload, dict):
        raise ValueError("el registro devolvio una respuesta inesperada")
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    lines = _pypi_lines(payload) if host == "pypi.org" else _npm_lines(payload)
    if not lines:
        raise ValueError("el registro no incluyo metadatos")
    return RenderedContent(title=lines[0], text="\n".join(lines), kind="text")


def _text(value: object, limit: int = _MAX_FIELD_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def _joined(items: list[str]) -> str:
    shown = ", ".join(items[:_MAX_DEPENDENCIES])
    return f"{shown} (+{len(items) - _MAX_DEPENDENCIES})" if len(items) > _MAX_DEPENDENCIES else shown


def _pypi_lines(payload: dict[str, object]) -> list[str]:
    info = payload.get("info")
    if not isinstance(info, dict):
        return []
    lines = [f"Paquete PyPI: {_text(info.get('name'), 120)} {_text(info.get('version'), 60)}".strip()]
    for label, key in (("Resumen", "summary"), ("Requiere Python", "requires_python")):
        if info.get(key):
            lines.append(f"{label}: {_text(info.get(key))}")
    first_license_line = (str(info.get("license") or "").splitlines() or [""])[0]
    licence = _text(info.get("license_expression") or first_license_line, 80)
    if licence:
        lines.append(f"Licencia: {licence}")
    uploaded = ""
    files = payload.get("urls")
    if isinstance(files, list):
        uploaded = next(
            (
                str(item["upload_time_iso_8601"])
                for item in files
                if isinstance(item, dict) and item.get("upload_time_iso_8601")
            ),
            "",
        )
    if uploaded:
        lines.append(f"Publicado: {_text(uploaded, 40)}")
    if info.get("yanked"):
        lines.append(f"RETIRADA (yanked): {_text(info.get('yanked_reason') or 'sin motivo')}")
    requires = info.get("requires_dist")
    if isinstance(requires, list) and requires:
        deps = [_text(item, 120) for item in requires if isinstance(item, str)]
        lines.append(f"Dependencias ({len(deps)}): {_joined(deps)}")
    urls = info.get("project_urls")
    pages = [f"{_text(k, 40)} {_text(v, 160)}" for k, v in urls.items()][:3] if isinstance(urls, dict) else []
    if not pages and info.get("home_page"):
        pages = [f"Homepage {_text(info.get('home_page'), 160)}"]
    if pages:
        lines.append("Paginas: " + ", ".join(pages))
    return lines


def _npm_lines(payload: dict[str, object]) -> list[str]:
    if not payload.get("name"):
        return []
    lines = [f"Paquete npm: {_text(payload.get('name'), 120)} {_text(payload.get('version'), 60)}".strip()]
    if payload.get("description"):
        lines.append(f"Resumen: {_text(payload.get('description'))}")
    engines = payload.get("engines")
    if isinstance(engines, dict) and engines:
        lines.append("Requiere: " + ", ".join(f"{_text(k, 30)} {_text(v, 40)}" for k, v in list(engines.items())[:4]))
    licence = payload.get("license")
    if licence:
        lines.append(f"Licencia: {_text(licence if isinstance(licence, str) else json.dumps(licence), 80)}")
    if payload.get("deprecated"):
        lines.append(f"DEPRECADO: {_text(payload.get('deprecated'))}")
    dependencies = payload.get("dependencies")
    if isinstance(dependencies, dict) and dependencies:
        deps = [f"{_text(k, 80)}@{_text(v, 40)}" for k, v in dependencies.items()]
        lines.append(f"Dependencias ({len(deps)}): {_joined(deps)}")
    repository = payload.get("repository")
    repo_url = repository.get("url") if isinstance(repository, dict) else repository
    pages = [
        f"{label} {_text(value, 160)}"
        for label, value in (("Homepage", payload.get("homepage")), ("Repo", repo_url))
        if value
    ]
    if pages:
        lines.append("Paginas: " + ", ".join(pages))
    return lines
