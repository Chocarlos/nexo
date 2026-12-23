"""Control del turno en vuelo de la cara Textual (NEXO-sv7.2, PJM#0251/#0252).

El bridge cancela el turno cuando se recibe ``/cancel`` (o un alias), Esc dos
veces o Ctrl+C. El watchdog solo avisa mientras el turno siga en vuelo.
"""

from __future__ import annotations

import time

STOP_COMMANDS = frozenset({"/cancel", "/stop", "/detener"})
# Ventana en la que un segundo Esc confirma la detencion: un Esc reflejo no debe
# tirar un turno largo.
ESCAPE_CONFIRM_SECONDS = 2.0


class TurnControlMixin:
    """Detener el turno en vuelo y conservar su exclusividad. Lo usa ``TerminalFaceApp``."""

    _stop_requested: bool
    _stop_armed_until: float
    _watchdog_warned: bool

    def _init_turn_control(self) -> None:
        self._stop_requested = False
        self._stop_armed_until = 0.0
        self._watchdog_warned = False

    def _begin_turn_control(self) -> None:
        """Prepara el control de un turno nuevo."""
        self._reset_turn_control()
        self._watchdog_warned = False

    def _reset_turn_control(self) -> None:
        """No hay turno en vuelo (termino o nunca empezo): olvidar su estado de detencion."""
        self._stop_requested = False
        self._stop_armed_until = 0.0

    @staticmethod
    def _is_stop_command(text: str) -> bool:
        return text.strip().lower() in STOP_COMMANDS

    def _turn_in_flight(self) -> bool:
        """Hay un turno que se puede detener.

        ``_busy`` no basta: tambien lo activa la carga del motor al arrancar, y
        entonces no hay nada que cancelar.
        """
        if not self._busy:  # type: ignore[attr-defined]
            return False
        return bool(self._bridge_turn_id) or self._bridge_chat_pending  # type: ignore[attr-defined]

    def request_stop_turn(self) -> None:
        """Detiene el turno en vuelo. Idempotente: un segundo aviso no repite la cancelacion."""
        if not self._turn_in_flight():
            return
        if self._stop_requested:
            self.notify("el turno ya se esta deteniendo", timeout=3)  # type: ignore[attr-defined]
            return
        self._stop_requested = True
        self._stop_armed_until = 0.0
        self._mark_phase_stopping()
        if not self._bridge_cancel():  # type: ignore[attr-defined]
            self._stop_requested = False  # el request no salio: permitir reintentar

    def _mark_phase_stopping(self) -> None:
        pill = self._phase_pill  # type: ignore[attr-defined]
        if pill is not None:
            pill.update("● deteniendo el turno...")

    def _escape_stop_turn(self) -> None:
        """Esc con un turno en vuelo: el primero arma la detencion, el segundo (en 2 s) la ejecuta."""
        now = time.monotonic()
        if now <= self._stop_armed_until:
            self.request_stop_turn()
            return
        self._stop_armed_until = now + ESCAPE_CONFIRM_SECONDS
        self.notify("Esc otra vez para detener el turno", timeout=ESCAPE_CONFIRM_SECONDS)  # type: ignore[attr-defined]

    def _watchdog_notice(self) -> None:
        """Pasado el plazo del watchdog: avisar una vez, sin soltar la exclusividad del turno."""
        if self._watchdog_warned:
            return
        self._watchdog_warned = True
        self.notify(  # type: ignore[attr-defined]
            "el turno sigue en curso; Esc dos veces o /cancel para detenerlo",
            severity="warning",
            timeout=8,
        )
