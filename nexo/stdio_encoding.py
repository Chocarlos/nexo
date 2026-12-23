"""UTF-8 explicito en los canales stdio de Nexo.

En Windows, cuando stdin/stdout/stderr van a un pipe o a un archivo, Python usa
la pagina de codigos ANSI (p. ej. cp1252): un consumidor UTF-8 recibe bytes
invalidos y los caracteres fuera de esa pagina lanzan ``UnicodeEncodeError``.
La CLI (salidas ``--json``), el servidor MCP stdio y el bridge del Desktop
fijan UTF-8 en sus canales con este helper en vez de depender de
``PYTHONIOENCODING``/``PYTHONUTF8`` del proceso padre.
"""

from __future__ import annotations

from typing import Any


def force_utf8(stream: Any) -> None:
    """Fuerza UTF-8 en un stream de texto (best-effort).

    Los streams sin ``reconfigure`` (``StringIO``, dobles de test, ``None`` en
    procesos sin consola) o que ya no admiten el cambio (cerrados) se dejan como
    estan: no hay canal ANSI que corregir y no debe romper el arranque.
    """

    try:
        stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def private_protocol_stdin(stream: Any) -> Any:
    """Saca el canal de requests del stdin estandar que heredan los subprocesos.

    En Windows, un hijo que hereda el stdin-pipe de un proceso cuyo hilo principal
    esta bloqueado leyendolo se cuelga al arrancar (incluso ``git --version`` o
    ``python -c``) hasta su timeout. El sidecar lee NDJSON justo asi, de modo que
    git, validaciones y comandos del agente lanzados por el bridge quedaban colgados.
    Se duplica el pipe a un descriptor privado no heredable para leer el protocolo y
    el stdin estandar (fd 0 y ``STD_INPUT_HANDLE``) pasa a ``os.devnull``: ningun hijo
    vuelve a ver el pipe aunque no pase ``stdin=DEVNULL``. Sin descriptor real (dobles
    de test, ``None``) devuelve el stream tal cual.
    """

    import os

    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return stream
    private = os.dup(fd)  # no heredable por defecto (PEP 446)
    devnull = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(devnull, fd)
    finally:
        os.close(devnull)
    if os.name == "nt" and fd == 0:
        import ctypes
        import msvcrt

        # dup2 solo actualiza STD_INPUT_HANDLE en procesos de consola; se fija siempre.
        ctypes.windll.kernel32.SetStdHandle(-10, msvcrt.get_osfhandle(0))  # STD_INPUT_HANDLE
    return open(private, encoding="utf-8", closefd=True)  # noqa: SIM115 - vive lo que el sidecar
