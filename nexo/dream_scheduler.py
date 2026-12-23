from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class DreamScheduleStatus:
    due: bool
    reasons: tuple[str, ...]
    last_dream_at: str
    last_dream_turn: int
    turn_interval: int
    interval_seconds: int
    turns_until_due: int
    seconds_until_due: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "due": self.due,
            "reasons": list(self.reasons),
            "last_dream_at": self.last_dream_at,
            "last_dream_turn": self.last_dream_turn,
            "turn_interval": self.turn_interval,
            "interval_seconds": self.interval_seconds,
            "turns_until_due": self.turns_until_due,
            "seconds_until_due": self.seconds_until_due,
        }


class DreamScheduler:
    def __init__(
        self,
        *,
        turn_interval: int = 10,
        interval_seconds: int = 14400,
        min_turns_before_idle: int = 1,
    ) -> None:
        self.turn_interval = max(1, int(turn_interval or 1))
        self.interval_seconds = max(60, int(interval_seconds or 60))
        self.min_turns_before_idle = max(1, int(min_turns_before_idle or 1))

    def evaluate(
        self,
        *,
        turn_count: int,
        last_dream_turn: int,
        last_dream_at: str,
        now: datetime | None = None,
    ) -> DreamScheduleStatus:
        current = now or datetime.now()
        reasons: list[str] = []
        turn_delta = max(0, turn_count - last_dream_turn)
        turns_until_due = max(0, self.turn_interval - turn_delta)
        if turn_delta >= self.turn_interval:
            reasons.append("intervalo de turnos cumplido")

        seconds_until_due: int | None = None
        if turn_count >= self.min_turns_before_idle and last_dream_at:
            try:
                last_dt = datetime.fromisoformat(last_dream_at)
                elapsed = current - last_dt
                seconds_until_due = max(0, int((timedelta(seconds=self.interval_seconds) - elapsed).total_seconds()))
                if elapsed >= timedelta(seconds=self.interval_seconds):
                    reasons.append("intervalo autonomo cumplido")
            except ValueError:
                reasons.append("marca temporal invalida")
                seconds_until_due = 0
        elif turn_count >= self.min_turns_before_idle and not last_dream_at:
            reasons.append("sin dream previo")
            seconds_until_due = 0

        return DreamScheduleStatus(
            due=bool(reasons),
            reasons=tuple(reasons),
            last_dream_at=last_dream_at,
            last_dream_turn=last_dream_turn,
            turn_interval=self.turn_interval,
            interval_seconds=self.interval_seconds,
            turns_until_due=turns_until_due,
            seconds_until_due=seconds_until_due,
        )
