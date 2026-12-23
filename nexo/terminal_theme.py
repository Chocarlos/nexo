"""Tokens visuales de Nexo para sus caras terminales (CLI/TUI/Textual).

Fuente unica del tema: replica los tokens de la direccion visual v1 del
Desktop (desktop/src/renderer/design/theme.css, aprobada por Carlos el
2026-10-06) adaptados a terminales — colores solidos en vez de rgba, y la
misma semantica de estado (ok/warn/bad) y de acento (azul por defecto).

Reglas de uso:
- Oscuro es el tema por defecto (igual que el Desktop sigue al sistema).
- NEXO_THEME=light|dark fuerza un tema; cualquier otro valor (o ausente)
  cae a oscuro. El cambio aplica al arrancar la cara, no en caliente.
- NO_COLOR (con cualquier valor, convencion nohostcolors) desactiva los
  ANSI de las caras de texto plano; las caras deben seguir siendo legibles
  en blanco y negro.

Contrastes: los pares text/muted/dim sobre bg/panel y ok/warn/bad como
texto sobre fondos de superficie reproducen los ratios AA (>=4.5:1) que el
Desktop verifica en desktop/src/renderer/design/contrast.test.ts.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import TextIO

__all__ = [
    "DARK",
    "LIGHT",
    "TerminalTheme",
    "ansi_fg",
    "colors_enabled",
    "current_theme",
    "paint",
    "strip_ansi",
    "terminal_literal",
    "visible_len",
    "fit_visible",
]

_THEME_ENV_VAR = "NEXO_THEME"
_NO_COLOR_ENV_VAR = "NO_COLOR"
_RESET = "\x1b[0m"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_TERMINAL_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class TerminalTheme:
    """Paleta solida de una cara terminal (hex con '#' para Textual/Rich y ANSI).

    Los tokens del kit F2/F3 (main..scrim, 2026-11-04) vienen de la tabla de la
    seccion 2 de internal/docs/design/tui-preview-spec.md. ``delete_bg`` expone
    el token ``del`` del diseno (``del`` es palabra reservada en Python); ``scrim``
    es el velo de modales y va en rgba, no en hex: solo lo consume el CSS Textual.
    """

    name: str
    bg: str
    panel: str
    panel2: str
    panel3: str
    line: str
    line2: str
    text: str
    muted: str
    dim: str
    accent: str
    ok: str
    warn: str
    bad: str
    main: str
    s3: str
    accw: str
    accf: str
    onf: str
    okw: str
    warnw: str
    badw: str
    add: str
    delete_bg: str
    scrim: str


# Oscuro: mapeo directo de los tokens dark de theme.css. line/line2 son
# solidos equivalentes a rgba(255,255,255,0.07/0.12) sobre las superficies.
DARK = TerminalTheme(
    name="dark",
    bg="#121211",  # --app
    panel="#161615",  # --side
    panel2="#212120",  # --s1
    panel3="#292927",  # --s2
    line="#2a2a28",
    line2="#3f3f3c",
    text="#ededea",  # --tx
    muted="#b3b3ad",  # --tx2
    dim="#9b9b96",  # --tx3
    accent="#6ea8ff",  # --acc (azul, data-theme=dark)
    ok="#4cbb87",  # --ok
    warn="#f5bd6c",  # --warn
    bad="#f0756e",  # --bad
    main="#1a1a19",  # --main (fondo del chat, tui-preview-spec seccion 2)
    s3="#333331",  # --s3 (hover)
    accw="#27313e",  # --accw (acento suave)
    accf="#2f6ae0",  # --accf (boton primario)
    onf="#ffffff",  # --onf (texto sobre boton primario)
    okw="#213028",  # --okw
    warnw="#3b301f",  # --warnw
    badw="#382624",  # --badw
    add="#202c25",  # --add (fondo de lineas anadidas en diffs)
    delete_bg="#322422",  # --del (fondo de lineas borradas; 'del' es palabra reservada)
    scrim="rgba(0,0,0,0.55)",  # --scrim (velo de modales)
)

# Claro: tokens light de theme.css; los acentos y estados van un punto mas
# oscuros que en el board para conservar AA sobre superficies claras.
LIGHT = TerminalTheme(
    name="light",
    bg="#ecece8",  # --app
    panel="#f4f4f1",  # --side
    panel2="#ffffff",  # --s1
    panel3="#f1f1ed",  # --s2
    line="#e2e2dc",
    line2="#d5d5cf",
    text="#1c1c19",  # --tx
    muted="#4c4c47",  # --tx2
    dim="#676761",  # --tx3
    accent="#205dd9",  # --acc (azul, data-theme=light)
    ok="#177149",  # --ok
    warn="#774a03",  # --warn
    bad="#b4342d",  # --bad
    main="#fbfbf9",  # --main (fondo del chat, tui-preview-spec seccion 2)
    s3="#e6e6e1",  # --s3 (hover)
    accw="#e3eaf5",  # --accw (acento suave)
    accf="#2f6ae0",  # --accf (boton primario)
    onf="#ffffff",  # --onf (texto sobre boton primario)
    okw="#e5efe9",  # --okw
    warnw="#f1ebe1",  # --warnw
    badw="#f7eae7",  # --badw
    add="#e7f0ea",  # --add (fondo de lineas anadidas en diffs)
    delete_bg="#f7ece9",  # --del (fondo de lineas borradas; 'del' es palabra reservada)
    scrim="rgba(28,28,22,0.28)",  # --scrim (velo de modales)
)


def current_theme(env: dict[str, str] | None = None) -> TerminalTheme:
    """Tema activo: NEXO_THEME=light fuerza claro; todo lo demas cae a oscuro."""
    source = os.environ if env is None else env
    if source.get(_THEME_ENV_VAR, "").strip().lower() == "light":
        return LIGHT
    return DARK


def colors_enabled(stream: TextIO | None = None, env: dict[str, str] | None = None) -> bool:
    """True si la cara de texto plano debe emitir ANSI: TTY, y sin NO_COLOR."""
    source = os.environ if env is None else env
    if _NO_COLOR_ENV_VAR in source:
        return False
    target = sys.stdout if stream is None else stream
    try:
        return bool(target.isatty())
    except Exception:
        return False


def ansi_fg(color_hex: str) -> str:
    """Secuencia ANSI 24-bit para un hex '#rrggbb'."""
    value = color_hex.lstrip("#")
    red = int(value[0:2], 16)
    green = int(value[2:4], 16)
    blue = int(value[4:6], 16)
    return f"\x1b[38;2;{red};{green};{blue}m"


def paint(text: str, color_hex: str, *, bold: bool = False, enabled: bool = True) -> str:
    """Envuelve texto en ANSI de color (y negrita); sin op, devuelve el texto."""
    if not enabled or not text:
        return text
    prefix = ansi_fg(color_hex) + ("\x1b[1m" if bold else "")
    return f"{prefix}{text}{_RESET}"


def strip_ansi(text: str) -> str:
    """Quita las secuencias ANSI; util para medir o comparar texto pintado."""
    return _ANSI_RE.sub("", text)


def terminal_literal(text: str) -> str:
    """Muestra los controles de un texto no confiable sin enviarlos al terminal."""
    return _TERMINAL_CONTROLS.sub(lambda match: f"\\x{ord(match[0]):02x}", text.replace("\r\n", "\n"))


def visible_len(text: str) -> int:
    """Longitud visible de una linea que puede contener ANSI."""
    return len(strip_ansi(text))


def fit_visible(text: str, width: int) -> str:
    """Ajusta texto (posiblemente pintado con ANSI) a un ancho visible exacto.

    Si sobrepasa, recorta por caracteres visibles y cierra con reset para que
    el color no sangre fuera del recorte; si se queda corto, rellena con
    espacios. Con width <= 0 devuelve cadena vacia.
    """
    if width <= 0:
        return ""
    if visible_len(text) == width:
        return text
    if visible_len(text) < width:
        return text + " " * (width - visible_len(text))
    budget = width
    parts: list[str] = []
    saw_ansi = False
    for token in re.split(r"(\x1b\[[0-9;]*m)", text):
        if not token:
            continue
        if _ANSI_RE.fullmatch(token):
            saw_ansi = True
            parts.append(token)
            continue
        if budget <= 0:
            break
        take = token[:budget]
        parts.append(take)
        budget -= len(take)
    clipped = "".join(parts)
    if saw_ansi and not clipped.endswith(_RESET):
        clipped += _RESET
    return clipped
