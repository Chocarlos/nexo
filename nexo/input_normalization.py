from __future__ import annotations

MOJIBAKE_BOM_PREFIXES = ("ï»¿",)
UNICODE_BOM_CHARS = "\ufeff\ufffe"


def strip_input_prefix_markers(value: object) -> str:
    """Remove BOM markers that can be injected by Windows terminal/stdin paths."""

    text = str(value or "")
    leading_len = len(text) - len(text.lstrip())
    leading = text[:leading_len]
    rest = text[leading_len:]
    while True:
        before = rest
        rest = rest.lstrip(UNICODE_BOM_CHARS)
        for marker in MOJIBAKE_BOM_PREFIXES:
            if rest.startswith(marker):
                rest = rest[len(marker) :]
                break
        if rest == before:
            return leading + rest
