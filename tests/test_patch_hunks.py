"""F2: la agrupacion de bloques es la misma en cliente y servidor (CRLF/LF/EOF)."""

from __future__ import annotations

import pytest

from nexo.patch_hunks import fingerprint_lines, hunk_fingerprint, render_unified
from nexo.patch_restore import HunkRestoreError, restore_hunk

FILLER = 12


def _body(first: str, mid: str, last: str, eol: str = "\n", final: bool = True) -> str:
    filler = [f"fila{i}" for i in range(FILLER)]
    lines = [first, *filler, mid, *filler, last]
    return eol.join(lines) + (eol if final else "")


def _client_hunks(before: str, after: str) -> list[list[str]]:
    """Bloques tal como los ve el cliente: parseo del diff mostrado."""
    hunks: list[list[str]] = []
    for line in render_unified(before, after, fromfile="a/x", tofile="b/x"):
        if line.startswith("@@"):
            hunks.append([])
        elif hunks:
            hunks[-1].append(line)
    return hunks


def _check(before: str, after: str, expected: str) -> None:
    assert len(_client_hunks(before, after)) == 3
    restored = restore_hunk(before, after, 1)
    assert restored == expected
    # y el cliente que manda la huella del bloque 2 obtiene el mismo resultado
    fp = fingerprint_lines(_client_hunks(before, after)[1])
    assert restore_hunk(before, after, 1, fp) == expected


def test_crlf_en_ambos_lados_restaura_solo_el_bloque_2() -> None:
    before = _body("a", "b", "c", eol="\r\n")
    after = _body("A", "B", "C", eol="\r\n")
    _check(before, after, _body("A", "b", "C", eol="\r\n"))


def test_sin_salto_final_restaura_solo_el_bloque_2() -> None:
    before = _body("a", "b", "c", final=False)
    after = _body("A", "B", "C", final=False)
    _check(before, after, _body("A", "b", "C", final=False))


def test_cambio_lf_a_crlf_no_desplaza_los_bloques() -> None:
    before = _body("a", "b", "c", eol="\n")
    after = _body("A", "B", "C", eol="\r\n")
    # el bloque 2 vuelve a "b" (con el salto de linea del snapshot); el resto queda como esta
    expected = _body("A", "B", "C", eol="\r\n").replace("B\r\n", "b\n")
    _check(before, after, expected)


def test_cambio_del_salto_final_no_desplaza_los_bloques() -> None:
    before = _body("a", "b", "c", final=False)
    after = _body("A", "B", "C", final=True)
    _check(before, after, _body("A", "b", "C", final=True))


def test_huella_distinta_se_rechaza_sin_escribir() -> None:
    before, after = _body("a", "b", "c"), _body("A", "B", "C")
    with pytest.raises(ValueError, match="huella"):
        restore_hunk(before, after, 1, fingerprint_lines(["-otro", "+bloque"]))


def test_huella_de_otro_bloque_se_rechaza() -> None:
    before, after = _body("a", "b", "c"), _body("A", "B", "C")
    other = hunk_fingerprint(before, after, 0)
    with pytest.raises(ValueError, match="huella"):
        restore_hunk(before, after, 1, other)


def test_huella_valor_fijo_compartido_con_el_renderer() -> None:
    # Mismo valor que desktop/src/renderer/diff/unifiedDiff.test.ts
    assert fingerprint_lines([" a", "-b", "+\u00f1 c"]) == "ff27b5d4143a7cbd"


def test_cambio_de_eol_solo_en_una_linea_intermedia_no_crea_un_bloque_fantasma() -> None:
    # Antes, el servidor (con keepends) veia un bloque extra por la linea con otro EOL y el
    # indice 1 del cliente revertia ESE bloque en vez del bloque real 2.
    base = [f"fila{i}" for i in range(81)]
    before_lines, after_lines = list(base), list(base)
    for i, text in ((0, "A"), (40, "B"), (80, "C")):
        after_lines[i] = text
    before = "\n".join(before_lines) + "\n"
    after_eol = [line + ("\r\n" if i == 20 else "\n") for i, line in enumerate(after_lines)]
    after = "".join(after_eol)
    assert len(_client_hunks(before, after)) == 3
    expected = "".join(line + ("\r\n" if i == 20 else "\n") for i, line in enumerate(after_lines))
    expected = expected.replace("B\n", "fila40\n")
    assert restore_hunk(before, after, 1) == expected


def _client_fingerprint(before: str, after: str, index: int) -> str:
    """Huella que calcula el cliente sobre el bloque ya censurado, como en el diff mostrado."""
    from nexo.redaction import redact_sensitive_text

    shown = redact_sensitive_text("\n".join(render_unified(before, after, fromfile="a/x", tofile="b/x")))
    hunks: list[list[str]] = [[]]
    for line in shown.splitlines():
        if line.startswith("@@"):
            hunks.append([])
        elif len(hunks) > 1:
            hunks[-1].append(line)
    return fingerprint_lines(hunks[index + 1])


def test_bloque_censurado_falla_con_codigo_propio_y_no_escribe() -> None:
    before = _body("a", "password=hunter2hunter2", "c")
    after = _body("A", "password=otroSecreto99999", "C")
    fingerprint = _client_fingerprint(before, after, 1)
    with pytest.raises(HunkRestoreError) as caught:
        restore_hunk(before, after, 1, fingerprint)
    assert caught.value.code == "hunk_redacted"


def test_bloque_en_un_diff_mas_largo_que_el_limite_falla_como_recortado() -> None:
    big = "".join(f"linea {i} " + "x" * 80 + "\n" for i in range(400))
    before, after = "ini\n" + big + "fin\n", "INI\n" + big.replace("x", "y") + "FIN\n"
    with pytest.raises(HunkRestoreError) as caught:
        restore_hunk(before, after, 0, "0" * 16)
    assert caught.value.code == "hunk_truncated"


def test_huella_distinta_normal_conserva_su_codigo() -> None:
    before, after = _body("a", "b", "c"), _body("A", "B", "C")
    with pytest.raises(HunkRestoreError) as caught:
        restore_hunk(before, after, 1, "0" * 16)
    assert caught.value.code == "hunk_fingerprint_mismatch"
    assert isinstance(caught.value, ValueError)
