from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

# NX-21: en el daemon de larga vida activity.log crecia sin limite. Rotacion
# por tamano (mismo criterio que JsonlStore) + retencion acotada de archives.
ACTIVITY_LOG_MAX_BYTES = 5 * 1024 * 1024
ACTIVITY_LOG_MAX_ARCHIVES = 3


@dataclass
class ActivityLogger:
    log_file: Path
    progress_listener: Callable[[str], None] | None = None

    def __post_init__(self) -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_if_needed(self) -> None:
        try:
            if not self.log_file.exists() or self.log_file.stat().st_size <= ACTIVITY_LOG_MAX_BYTES:
                return
            archive = self.log_file.with_suffix(f"{self.log_file.suffix}.{datetime.now():%Y%m%d_%H%M%S}.old")
            self.log_file.rename(archive)
            self._prune_archives()
        except OSError as exc:
            _LOGGER.warning("No se pudo rotar activity.log: %s", exc)

    def _prune_archives(self) -> None:
        archives = sorted(self.log_file.parent.glob(f"{self.log_file.name}.*.old"))
        for stale in archives[:-ACTIVITY_LOG_MAX_ARCHIVES] if len(archives) > ACTIVITY_LOG_MAX_ARCHIVES else []:
            try:
                stale.unlink()
            except OSError:
                continue

    def info(self, message: str) -> None:
        self._write("INFO", message)

    def warning(self, message: str) -> None:
        self._write("WARN", message)

    def error(self, message: str) -> None:
        self._write("ERROR", message)

    def command(self, message: str) -> None:
        self._write("COMMAND", message)

    def progress(self, message: str) -> None:
        self._write("PROGRESS", message)
        if self.progress_listener is None:
            return
        try:
            self.progress_listener(message)
        except Exception:
            self._write("WARN", "Fallo el progress_listener local.")

    def _write(self, level: str, message: str) -> None:
        from nexo.redaction import redact_sensitive_text

        self._rotate_if_needed()
        timestamp = datetime.now().isoformat(timespec="seconds")
        safe_message = redact_sensitive_text(message)
        with self.log_file.open("a", encoding="utf-8") as handle:
            handle.write(f"[{timestamp}] {level}: {safe_message}\n")
