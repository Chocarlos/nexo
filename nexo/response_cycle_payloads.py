from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexo.context_virtualizer import ContextWindow


def context_windows_payload(windows: tuple[ContextWindow, ...]) -> tuple[dict[str, object], ...]:
    return tuple(
        {
            "name": window.name,
            "budget_ratio": window.budget_ratio,
            "items": list(window.items[:6]),
        }
        for window in windows
        if window.rendered_text
    )
