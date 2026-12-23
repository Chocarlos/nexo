"""Contratos del tema terminal: tokens anclados a theme.css del Desktop.

La fuente unica de la direccion visual es desktop/src/renderer/design/theme.css;
este modulo replica esos tokens para las caras terminales. Estos tests exigen
que ambas superficies sigan declarando la MISMA paleta (divergencia = bug).
"""

from __future__ import annotations

import re
from io import StringIO
from pathlib import Path

import pytest

from nexo.terminal_theme import (
    DARK,
    LIGHT,
    TerminalTheme,
    ansi_fg,
    colors_enabled,
    current_theme,
    fit_visible,
    paint,
    strip_ansi,
    visible_len,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
THEME_CSS = REPO_ROOT / "desktop" / "src" / "renderer" / "design" / "theme.css"


def _css_vars(theme_name: str) -> dict[str, str]:
    text = THEME_CSS.read_text(encoding="utf-8")
    if theme_name == "dark":
        block = text.split('[data-theme="light"]')[0]
    else:
        block = text.split('[data-theme="light"]')[1]
    accent_rule = re.search(r"\[data-accent=\"blue\"\]\s*\{([^}]*)\}", text)
    assert accent_rule is not None, "theme.css debe declarar el acento blue"
    block += accent_rule.group(1)
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", block))


def test_dark_tokens_replican_theme_css_del_desktop() -> None:
    css = _css_vars("dark")
    assert DARK.bg == css["app"]
    assert DARK.panel == css["side"]
    assert DARK.panel2 == css["s1"]
    assert DARK.panel3 == css["s2"]
    assert DARK.text == css["tx"]
    assert DARK.muted == css["tx2"]
    assert DARK.dim == css["tx3"]
    assert DARK.accent == css["acc-d"]
    assert DARK.ok == css["ok"]
    assert DARK.warn == css["warn"]
    assert DARK.bad == css["bad"]


def test_light_tokens_replican_theme_css_del_desktop() -> None:
    css = _css_vars("light")
    assert LIGHT.bg == css["app"]
    assert LIGHT.panel == css["side"]
    assert LIGHT.panel2 == css["s1"]
    assert LIGHT.panel3 == css["s2"]
    assert LIGHT.text == css["tx"]
    assert LIGHT.muted == css["tx2"]
    assert LIGHT.dim == css["tx3"]
    assert LIGHT.accent == css["acc-l"]
    assert LIGHT.ok == css["ok"]
    assert LIGHT.warn == css["warn"]
    assert LIGHT.bad == css["bad"]


def test_kit_tokens_replican_la_tabla_del_tui_preview() -> None:
    """Tokens del kit F2/F3: valores EXACTOS de la seccion 2 de tui-preview-spec.md."""
    # (campo, oscuro, claro); delete_bg expone el token "del" del diseno.
    pares = [
        ("main", "#1a1a19", "#fbfbf9"),
        ("s3", "#333331", "#e6e6e1"),
        ("accw", "#27313e", "#e3eaf5"),
        ("accf", "#2f6ae0", "#2f6ae0"),
        ("onf", "#ffffff", "#ffffff"),
        ("okw", "#213028", "#e5efe9"),
        ("warnw", "#3b301f", "#f1ebe1"),
        ("badw", "#382624", "#f7eae7"),
        ("add", "#202c25", "#e7f0ea"),
        ("delete_bg", "#322422", "#f7ece9"),
        ("scrim", "rgba(0,0,0,0.55)", "rgba(28,28,22,0.28)"),
    ]
    for campo, oscuro, claro in pares:
        assert getattr(DARK, campo) == oscuro, campo
        assert getattr(LIGHT, campo) == claro, campo


def test_kit_tokens_como_variables_css_de_textual() -> None:
    """styles.py expone los tokens del kit como variables $ para el CSS del kit."""
    from nexo.terminal.theme.styles import _css_vars

    for tema in (DARK, LIGHT):
        bloque = _css_vars(tema)
        for nombre in ("$main", "$s3", "$accw", "$accf", "$onf", "$okw", "$warnw", "$badw", "$add", "$del", "$scrim"):
            assert f"{nombre}:" in bloque, (tema.name, nombre)
        assert f"$scrim: {tema.scrim};" in bloque


def test_current_theme_default_y_forzado() -> None:
    assert current_theme({}).name == "dark"
    assert current_theme({"NEXO_THEME": "light"}).name == "light"
    assert current_theme({"NEXO_THEME": "LIGHT"}).name == "light"
    assert current_theme({"NEXO_THEME": "garbage"}).name == "dark"
    assert current_theme({"NEXO_THEME": ""}).name == "dark"


def test_colors_enabled_respeta_no_color() -> None:
    class _FakeTTY(StringIO):
        def isatty(self) -> bool:
            return True

    assert colors_enabled(_FakeTTY(), {}) is True
    assert colors_enabled(_FakeTTY(), {"NO_COLOR": "1"}) is False
    assert colors_enabled(_FakeTTY(), {"NO_COLOR": ""}) is False


def test_ansi_fg_formatea_truecolor() -> None:
    assert ansi_fg("#6ea8ff") == "\x1b[38;2;110;168;255m"
    assert ansi_fg("6ea8ff") == "\x1b[38;2;110;168;255m"


def test_paint_con_y_sin_color() -> None:
    painted = paint("hola", "#6ea8ff", enabled=True)
    assert painted.startswith("\x1b[38;2;110;168;255m")
    assert painted.endswith("\x1b[0m")
    assert paint("hola", "#6ea8ff", enabled=False) == "hola"
    assert paint("hola", "#6ea8ff", enabled=True) != "hola"
    assert paint("", "#6ea8ff", enabled=True) == ""


def test_paint_negrita() -> None:
    painted = paint("hola", "#6ea8ff", bold=True, enabled=True)
    assert "\x1b[1m" in painted


def test_strip_ansi_y_visible_len() -> None:
    painted = paint("abc", "#6ea8ff") + "de"
    assert strip_ansi(painted) == "abcde"
    assert visible_len(painted) == 5


@pytest.mark.parametrize(
    ("text", "width", "expected_visible"),
    [
        ("hola", 6, 6),
        ("hola mundo", 4, 4),
        ("", 3, 3),
        ("hola", 0, 0),
    ],
)
def test_fit_visible_ajusta_ancho(text: str, width: int, expected_visible: int) -> None:
    fitted = fit_visible(text, width)
    assert visible_len(fitted) == expected_visible


def test_fit_visible_recorte_no_sangra_color() -> None:
    painted = paint("abcdef", "#6ea8ff")
    clipped = fit_visible(painted, 3)
    assert strip_ansi(clipped) == "abc"
    assert clipped.endswith("\x1b[0m")


def test_fit_visible_rellena_con_color() -> None:
    painted = fit_visible(paint("ab", "#6ea8ff"), 5)
    assert visible_len(painted) == 5
    assert strip_ansi(painted) == "ab   "


def test_themes_son_congelados() -> None:
    with pytest.raises(AttributeError):
        DARK.name = "otro"  # type: ignore[misc]
    assert isinstance(DARK, TerminalTheme)
    assert isinstance(LIGHT, TerminalTheme)


# --- Caras: la app Textual consume el tema (la TUI clasica se retiro) ---------


def test_textual_css_usa_tokens_nexo_sin_paleta_github() -> None:
    pytest.importorskip("textual")
    from nexo.terminal.app import TerminalFaceApp

    legacy_github = (
        "#0d1117",
        "#161b22",
        "#21262d",
        "#30363d",
        "#3d444d",
        "#58a6ff",
        "#3fb950",
        "#d29922",
        "#f85149",
        "#e6edf3",
        "#8b949e",
        "#6e7681",
    )
    for hex_color in legacy_github:
        assert hex_color not in TerminalFaceApp.CSS
    assert DARK.bg in TerminalFaceApp.CSS
    assert DARK.accent in TerminalFaceApp.CSS
    assert "@text-hex" not in TerminalFaceApp.CSS


def test_textual_css_parsea_con_textual() -> None:
    pytest.importorskip("textual")
    from textual.css.stylesheet import Stylesheet

    from nexo.terminal.app import TerminalFaceApp

    stylesheet = Stylesheet()
    stylesheet.add_source(TerminalFaceApp.CSS)
    stylesheet.parse()
