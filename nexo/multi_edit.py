"""Bounded SEARCH/REPLACE against a single, immutable UTF-8 snapshot."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from nexo.cancellation import raise_if_cancelled

MAX_EDIT_FILE_BYTES = 512 * 1024
MAX_EDITS = 32
MAX_HUNK_BYTES = 64 * 1024

EDIT_LIST_SCHEMA: dict[str, object] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_EDITS,
    "items": {
        "type": "object",
        "properties": {
            "search": {"type": "string", "minLength": 1, "maxLength": MAX_HUNK_BYTES},
            "replace": {"type": "string", "maxLength": MAX_HUNK_BYTES},
            "occurrence": {"type": "integer", "minimum": 1},
        },
        "required": ["search", "replace"],
        "additionalProperties": False,
    },
}


class EditConflict(ValueError):
    """The proposed edit cannot be applied to the selected revision."""


def normalize_expected_sha256(digest: str) -> str:
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
        raise ValueError("expected_sha256 debe ser el SHA-256 completo del archivo.")
    return digest.lower()


def verify_edit_digest(original: bytes, expected_sha256: str) -> None:
    if hashlib.sha256(original).hexdigest() != expected_sha256:
        raise EditConflict("La revision del archivo cambio. Vuelve a leerlo antes de editar.")


def apply_search_replace(original: bytes, edits: Sequence[object]) -> tuple[str, str]:
    if b"\x00" in original:
        raise ValueError("multi_edit_file requiere un archivo de texto UTF-8.")
    try:
        source = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("multi_edit_file requiere un archivo de texto UTF-8.") from exc
    if not isinstance(edits, (list, tuple)) or not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError(f"edits debe contener entre 1 y {MAX_EDITS} bloques SEARCH/REPLACE.")

    # Preserve CRLF on Windows and when running against Windows sources from POSIX.
    # Mixed newline files use the literal strings provided in the edit.
    crlf_count = source.count("\r\n")
    crlf = crlf_count > 0 and crlf_count == source.count("\n") == source.count("\r")
    spans: list[tuple[int, int, str]] = []
    output_bytes = len(original)
    for hunk in edits:
        raise_if_cancelled()
        if not isinstance(hunk, dict) or not hunk.keys() <= {"search", "replace", "occurrence"}:
            raise ValueError("Cada bloque requiere search y replace, con occurrence opcional.")
        search, replacement, occurrence = hunk.get("search"), hunk.get("replace"), hunk.get("occurrence", 1)
        if not isinstance(search, str) or not search or not isinstance(replacement, str):
            raise ValueError("search debe ser texto no vacio y replace debe ser texto.")
        if type(occurrence) is not int or not 1 <= occurrence <= len(source):
            raise ValueError("occurrence debe identificar una coincidencia desde 1.")
        if crlf:
            search = search.replace("\r\n", "\n").replace("\n", "\r\n")
            replacement = replacement.replace("\r\n", "\n").replace("\n", "\r\n")
        search_bytes, replacement_bytes = len(search.encode("utf-8")), len(replacement.encode("utf-8"))
        if max(search_bytes, replacement_bytes) > MAX_HUNK_BYTES or "\x00" in search or "\x00" in replacement:
            raise ValueError("El bloque contiene datos no admitidos o excede el limite de tamano.")
        start = _locate(source, search, occurrence, allow_repeated="occurrence" in hunk)
        spans.append((start, start + len(search), replacement))
        output_bytes += replacement_bytes - search_bytes

    if output_bytes > MAX_EDIT_FILE_BYTES:
        raise ValueError("El archivo resultante excede el limite para multi_edit_file.")
    parts: list[str] = []
    previous = 0
    for start, end, replacement in sorted(spans):
        if start < previous:
            raise EditConflict("Los bloques SEARCH/REPLACE se superponen.")
        parts.extend((source[previous:start], replacement))
        previous = end
    parts.append(source[previous:])
    return source, "".join(parts)


def _locate(source: str, search: str, occurrence: int, *, allow_repeated: bool) -> int:
    start = -1
    for index in range(occurrence):
        if index % 1024 == 0:
            raise_if_cancelled()
        start = source.find(search, start + 1)
        if start < 0:
            raise EditConflict("El bloque SEARCH/REPLACE no coincide con la revision indicada.")
    if not allow_repeated and source.find(search, start + 1) >= 0:
        raise EditConflict("El bloque coincide varias veces. Indica occurrence o incluye mas contexto.")
    return start
