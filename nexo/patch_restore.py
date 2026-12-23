"""Reversion parcial calculada por el servidor a partir de su snapshot."""

from __future__ import annotations

from nexo.patch_hunks import DIFF_CHAR_LIMIT, hunk_fingerprint, hunk_groups, hunk_text, render_unified
from nexo.redaction import redact_sensitive_text


class HunkRestoreError(ValueError):
    """Fallo cerrado de la reversion por bloque, con un codigo estable que la UI traduce."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def restore_hunk(before: str, after: str, index: int, fingerprint: str = "") -> str:
    """Revierte un grupo del mismo algoritmo/contexto que el diff mostrado.

    El cliente selecciona un indice (y opcionalmente la huella del bloque que vio);
    nunca aporta contenido que vaya a disco. La agrupacion es la compartida con el
    cliente (sin finales de linea), asi CRLF/LF no desplazan los bloques. Conserva
    los finales de linea y las modificaciones de otros bloques.
    """
    if type(index) is not int or not 0 <= index < 100:
        raise HunkRestoreError("hunk_index_invalid", "hunk_index invalido")
    groups = hunk_groups(before, after)
    if index >= len(groups):
        raise HunkRestoreError("hunk_unavailable", "hunk no disponible")
    if fingerprint and hunk_fingerprint(before, after, index) != fingerprint.strip().lower():
        raise _fingerprint_error(before, after, index)
    new = after.splitlines(keepends=True)
    old = before.splitlines(keepends=True)
    for tag, old_start, old_end, new_start, new_end in reversed(groups[index]):
        if tag != "equal":
            new[new_start:new_end] = old[old_start:old_end]
    return "".join(new)


def _fingerprint_error(before: str, after: str, index: int) -> HunkRestoreError:
    """Distingue por que la huella del cliente no coincide, para ofrecer la alternativa correcta.

    El diff publicado esta censurado y recortado: si el bloque contiene algo que la censura
    altera, o el diff del archivo supera el limite, el cliente nunca puede reproducir la huella
    del bloque real. Fallar cerrado es correcto; recargar no lo arregla, revertir el archivo o
    el turno si.
    """
    if (text := hunk_text(before, after, index)) and redact_sensitive_text(text) != text:
        return HunkRestoreError(
            "hunk_redacted", "el bloque contiene datos censurados en el diff; revierte el archivo o el turno"
        )
    diff = "\n".join(render_unified(before, after, fromfile="a/x", tofile="b/x"))
    if len(diff) > DIFF_CHAR_LIMIT:
        return HunkRestoreError("hunk_truncated", "el diff del archivo se recorto; revierte el archivo o el turno")
    return HunkRestoreError(
        "hunk_fingerprint_mismatch",
        "el bloque cambio desde que se mostro el diff (huella distinta); recarga los cambios",
    )
