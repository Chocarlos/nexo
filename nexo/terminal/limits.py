"""Constantes de cadencia y limites de la cara Textual (sin dependencias de UI)."""

from __future__ import annotations

# Orden de ciclado del effort para la tecla/click.
_EFFORT_CYCLE = ("none", "low", "medium", "high", "xhigh")

# El snapshot de modelo/salud se reutiliza hasta expirar su TTL.
# ProviderRegistry cachea tambien los healthchecks de red.

# Limite de nodos del scrollback del chat: sin limite, cada mensaje montado
# encarece el layout del VerticalScroll y una sesion larga degrada linealmente.
_CHAT_SCROLLBACK_MAX_NODES = 400

# Ancho minimo (columnas) para mostrar el sidebar: por debajo, sus 40 columnas
# fijas aplastarian el chat y la barra de entrada (el input es el protagonista).
_SIDEBAR_MIN_COLS = 84

# Limite del watchdog del turno: pasado este tiempo la cara AVISA una vez de que el
# turno sigue en curso y como detenerlo (Esc dos veces, /cancel o Ctrl+C). NO libera
# la exclusividad: el worker del turno no puede matarse (hilo no-daemon) y soltar la
# cara dejaba lanzar un segundo engine.process solapado con el primero (PJM#0252).
_TURN_WATCHDOG_SECONDS = 180.0
