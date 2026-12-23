"""Seguridad de los payloads de adjuntos que cruzan el bridge hacia el renderer.

Dos reglas, una por frontera:

- ``protocol_safe_attachment_payload``: ningun payload de adjunto publica rutas, URIs ni
  directorios (antes vivia en ``multiplexer.py``).
- ``validate_correction_preview``: el texto que el usuario corrige tiene que poder volver al
  renderer. El proceso principal de Electron valida cada evento con ``safeExtractedText``
  (``desktop/src/main/ndjson.ts``) y descarta el evento completo si el texto contiene rutas,
  secretos sin redactar, esquemas peligrosos o URLs con credenciales. Si Python guardara una
  correccion que ese filtro rechaza, la correccion quedaria persistida y el usuario no veria
  respuesta. Por eso la regla se aplica ANTES de guardar y es la misma que la del renderer
  (``tests/test_bridge_attachment_payload.py`` y ``desktop/src/main/ndjson.test.ts`` comparten
  la tabla de casos).
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")

# Limite del texto corregido: el del artefacto durable (nexo.attachment_artifacts).
CORRECTION_PREVIEW_MAX_CHARS = 100_000
# Limite de revision aceptado en el wire (evita enteros absurdos; la revision real crece de 1 en 1).
MAX_EXPECTED_REVISION = 2**31 - 1


def protocol_safe_attachment_payload(value: Mapping[str, object]) -> dict[str, Any]:
    def visit(item: object, *, key: str = "") -> object:
        normalized_key = key.casefold()
        if any(marker in normalized_key for marker in ("path", "uri", "directory")):
            raise ValueError("payload de adjunto contiene una ruta")
        if isinstance(item, Mapping):
            return {str(child_key): visit(child, key=str(child_key)) for child_key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [visit(child, key=key) for child in item]
        if isinstance(item, str):
            lowered = item.casefold()
            if lowered.startswith("file://") or item.startswith(("/", "\\")) or _WINDOWS_PATH_RE.match(item):
                raise ValueError("payload de adjunto contiene una ruta")
            return item
        if item is None or isinstance(item, (bool, int, float)):
            return item
        raise ValueError("payload de adjunto no serializable")

    result = visit(value)
    if not isinstance(result, dict):
        raise ValueError("payload de adjunto invalido")
    encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    if len(encoded) > 512 * 1024:
        raise ValueError("payload de extraccion excede el limite")
    return result


class CorrectionPreviewRejected(ValueError):
    """El texto corregido no puede cruzar el bridge; ``reason`` es un codigo estable."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# Espejo de safeExtractedText (desktop/src/main/ndjson.ts). Sin la bandera MULTILINE: ``^`` solo casa al
# inicio del texto, igual que en JavaScript.
_SECRET_RE = re.compile(
    r"bearer\s+(?!\[REDACTED)\S+"
    r"|(?:token|api[_-]?key|authorization|password|secret|credential)\s*[:=]\s*(?!\[REDACTED)\S+",
    re.IGNORECASE,
)
_SCHEME_RE = re.compile(r"(?:file://|data:|javascript:|vbscript:)", re.IGNORECASE)
_DRIVE_PATH_RE = re.compile(r"(?:^|\s)[A-Za-z]:[\\/]\S*")
_UNC_PATH_RE = re.compile(r"(?:^|\s)\\\\\S+")
_POSIX_PATH_RE = re.compile(r"(?:^|\s)/\S+")
_TRAVERSAL_RE = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_URL_RE = re.compile(r"https?://[^\s]+", re.IGNORECASE)
_ALLOWED_CONTROLS = {"\t", "\n", "\r"}


def _has_forbidden_character(text: str) -> bool:
    for character in text:
        if character in _ALLOWED_CONTROLS:
            continue
        code = ord(character)
        if code < 0x20 or 0x7F <= code <= 0x9F or unicodedata.category(character) == "Cf":
            return True
    return False


def _unsafe_url(text: str) -> bool:
    for match in _URL_RE.finditer(text):
        try:
            parts = urlsplit(match.group(0))
            host = parts.hostname
            username, password = parts.username, parts.password
        except ValueError:
            return True
        if not host or username or password or parts.query or parts.fragment:
            return True
    return False


def validate_correction_preview(text: object) -> str:
    """Devuelve ``text`` si el renderer lo aceptaria; si no, ``CorrectionPreviewRejected`` con un codigo.

    Codigos: ``type`` (no es texto), ``length`` (excede el limite), ``control`` (caracteres de control o
    invisibles), ``secret`` (credencial sin redactar), ``scheme`` (file:, data:, javascript:), ``path``
    (ruta local o relativa con ``..``), ``url`` (URL con credenciales, parametros o fragmento).
    """

    if not isinstance(text, str):
        raise CorrectionPreviewRejected("type", "El texto corregido debe ser una cadena")
    if len(text) > CORRECTION_PREVIEW_MAX_CHARS:
        raise CorrectionPreviewRejected("length", "El texto corregido excede el limite permitido")
    if _has_forbidden_character(text):
        raise CorrectionPreviewRejected("control", "El texto corregido contiene caracteres de control o invisibles")
    if _SECRET_RE.search(text):
        raise CorrectionPreviewRejected("secret", "El texto corregido contiene una credencial sin redactar")
    if _SCHEME_RE.search(text):
        raise CorrectionPreviewRejected("scheme", "El texto corregido contiene un esquema no permitido")
    if (
        _DRIVE_PATH_RE.search(text)
        or _UNC_PATH_RE.search(text)
        or _POSIX_PATH_RE.search(text)
        or _TRAVERSAL_RE.search(text)
    ):
        raise CorrectionPreviewRejected("path", "El texto corregido contiene una ruta local")
    if _unsafe_url(text):
        raise CorrectionPreviewRejected("url", "El texto corregido contiene una URL con credenciales o parametros")
    return text
