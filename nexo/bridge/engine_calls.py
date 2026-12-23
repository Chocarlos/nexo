"""Invocacion de turnos con capacidades opcionales y compatibilidad explicita."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def process_turn(
    engine: Any,
    command_text: str,
    attachment_ids: tuple[str, ...],
    *,
    progress_callback: Callable[[Any], None],
    stream_callback: Callable[[str], None],
    mission_mode: str | None = None,
    allow_legacy_attachments: bool = False,
) -> Any:
    kwargs: dict[str, Any] = {"progress_callback": progress_callback, "stream_callback": stream_callback}
    if mission_mode is not None:
        kwargs["mission_mode"] = mission_mode
    if not attachment_ids:
        return engine.process(command_text, **kwargs)
    try:
        return engine.process(command_text, attachment_ids=attachment_ids, **kwargs)
    except TypeError:
        if not allow_legacy_attachments:
            raise
        return engine.process(command_text, **kwargs)
