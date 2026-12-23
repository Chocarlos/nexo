"""Sonda Pilot aislada: colores finales de segmentos Rich, no pares de tokens."""

from __future__ import annotations

from typing import Any

from textual.geometry import Region


def contrast(foreground: tuple[int, ...], background: tuple[int, ...]) -> float:
    def luminance(rgb: tuple[int, ...]) -> float:
        channels = [value / 255 for value in rgb]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    bright, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (bright + 0.05) / (dark + 0.05)


def visible_region(widget: Any) -> Region:
    # El compositor ya aplica clipping, scroll, docks, overlays y ancestros ocultos.
    geometry = widget.screen._compositor.visible_widgets.get(widget)
    if geometry is None:
        return Region()
    region, clip = geometry
    return region.intersection(clip).intersection(widget.screen.region)


def measure(widget: Any) -> list[dict[str, Any]]:
    """render_lines incluye estilos de componentes, Rich inline, tintes y opacidad.

    Se recorta contra los ancestros: contenido desplazado fuera de vista no cuenta.
    El texto usa 4.5 (incluida puntuacion de codigo); los glifos UI usan 3.
    """
    visible = visible_region(widget)
    if not visible:
        return []
    crop = Region(visible.x - widget.region.x, visible.y - widget.region.y, visible.width, visible.height)
    samples = []
    for strip in widget.render_lines(crop):
        for segment in strip:
            if not segment.text.strip():
                continue
            style = widget.rich_style + (segment.style or widget.rich_style)
            assert style.color is not None and style.bgcolor is not None, (widget, segment)
            foreground = tuple(style.color.get_truecolor())
            background = tuple(style.bgcolor.get_truecolor())
            threshold = (
                3.0 if segment.text.strip() in {"\u25cf", "\u25cb", "\u25b2", "\u25bc", "\u25be", "\u25b4"} else 4.5
            )
            # Bordes decorativos no son controles ni texto.
            if all(char.isspace() or "\u2500" <= char <= "\u259f" for char in segment.text):
                continue
            samples.append(
                {
                    "ratio": contrast(foreground, background),
                    "threshold": threshold,
                    "text": segment.text.strip(),
                    "fg": foreground,
                    "bg": background,
                }
            )
    return samples
