"""Contraste WCAG de los pares de tokens del diseno (tui-preview-spec seccion 2).

Calcula el ratio sobre los VALORES de los tokens de nexo/terminal_theme.py
para los pares de la especificacion en oscuro y claro, y exige >= 4,5:1 en
texto y >= 3:1 en indicadores graficos. Si un par del diseno no llega, el
test FALLA con el numero medido: el valor no se cambia sin decision del
diseno (reportarlo, no parchearlo).
"""

from __future__ import annotations

import pytest

from nexo.terminal_theme import DARK, LIGHT, TerminalTheme

#: Umbral AA para texto y para indicadores graficos (WCAG 2.1).
TEXTO = 4.5
INDICADOR = 3.0


def _luminancia(hex_color: str) -> float:
    value = hex_color.lstrip("#")
    canales = [int(value[indice : indice + 2], 16) / 255 for indice in (0, 2, 4)]
    lineal = [canal / 12.92 if canal <= 0.04045 else ((canal + 0.055) / 1.055) ** 2.4 for canal in canales]
    return sum(canal * peso for canal, peso in zip(lineal, (0.2126, 0.7152, 0.0722)))


def ratio(foreground: str, background: str) -> float:
    """Ratio WCAG (>=1) entre dos colores hex."""
    lum_fg = _luminancia(foreground)
    lum_bg = _luminancia(background)
    clara, oscura = sorted((lum_fg, lum_bg), reverse=True)
    return (clara + 0.05) / (oscura + 0.05)


# Pares de la seccion 2 de la especificacion: (nombre_token_fg, nombre_token_bg, umbral).
_PARES_TEXTO = [
    *[
        (fg, bg) for fg in ("text", "muted", "dim") for bg in ("bg", "panel", "main", "panel2", "panel3")
    ],  # tx/tx2/tx3 sobre app, side, main, s1, s2
    ("accent", "main"),  # acc sobre main
    ("onf", "accf"),  # texto sobre boton primario
    ("ok", "panel2"),
    ("bad", "panel2"),
    ("warn", "panel2"),  # estados sobre s1
    ("text", "add"),
    ("text", "delete_bg"),  # tx sobre add y del
    ("ok", "add"),  # ok sobre add (lineas anadidas)
    ("bad", "delete_bg"),  # bad sobre del (lineas borradas)
    ("dim", "add"),
    ("dim", "delete_bg"),  # numeracion de linea del DiffView
]

_PARES_INDICADOR = [
    ("ok", "okw"),
    ("bad", "badw"),
    ("warn", "warnw"),  # iconos/chips de estado sobre su tinte
]


@pytest.mark.parametrize("nombre_tema", ["dark", "light"])
@pytest.mark.parametrize(
    "par",
    [(fg, bg, TEXTO) for fg, bg in _PARES_TEXTO] + [(fg, bg, INDICADOR) for fg, bg in _PARES_INDICADOR],
    ids=lambda value: str(value),
)
def test_par_del_diseno_cumple_aa(nombre_tema: str, par: tuple[str, str, float]) -> None:
    tema: TerminalTheme = DARK if nombre_tema == "dark" else LIGHT
    fg_token, bg_token, umbral = par
    medido = ratio(getattr(tema, fg_token), getattr(tema, bg_token))
    print(f"{nombre_tema} {fg_token} sobre {bg_token} (umbral {umbral}): {medido:.2f}:1")
    assert medido >= umbral, (
        f"{nombre_tema}: {fg_token} sobre {bg_token} mide {medido:.2f}:1 "
        f"y el umbral es {umbral}:1 — par del diseno que NO llega a AA"
    )


def test_minimo_por_tema_y_grupo() -> None:
    """Resumen del par mas justo de cada grupo, para vigilar regresiones del diseno."""
    for nombre_tema, tema in (("dark", DARK), ("light", LIGHT)):
        texto = min(ratio(getattr(tema, fg), getattr(tema, bg)) for fg, bg in _PARES_TEXTO)
        indicador = min(ratio(getattr(tema, fg), getattr(tema, bg)) for fg, bg in _PARES_INDICADOR)
        print(f"{nombre_tema}: minimo texto {texto:.2f}:1, minimo indicador {indicador:.2f}:1")
        assert texto >= TEXTO
        assert indicador >= INDICADOR
