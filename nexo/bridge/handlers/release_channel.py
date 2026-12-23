"""Canal de actualizaciones por GitHub Releases: comprobacion y descarga explicitas.

El host retiene, por conversacion, la oferta verificada por ``GitHubReleaseChannel``;
el renderer nunca aporta una URL ni una ruta. La carpeta de destino la elige el
usuario en un dialogo nativo del proceso principal (operacion ``prepare_download``) y
la descarga exige ademas un grant de un uso ligado a la oferta exacta y a esa carpeta.
No lanza el instalador ni toca licencia ni datos. Un SHA-256 del mismo canal prueba
integridad de los bytes, no la identidad del editor.

La red es opt-in en cada paso: construir el handler o negociar la feature no hace I/O.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.egress_policy import is_privacy_strict
from nexo.http_handlers.http_action_grants import HttpActionGrantStore, http_action_digest
from nexo.updater import GitHubReleaseChannel, ReleaseOffer, _version_tuple

OPERATIONS = frozenset({"check", "prepare_download", "download"})
_KIND = "desktop_release_download"
_COMMON = {"type", "id", "conversation_id", "operation"}
_FIELDS: Mapping[str, frozenset[str]] = {
    "check": frozenset({"repository", "target", "current_version", "package_format"}),
    "prepare_download": frozenset({"output_dir"}),
    "download": frozenset({"approval_id", "confirmation_token", "approved"}),
}
_REQUIRED: Mapping[str, frozenset[str]] = {
    "check": frozenset({"repository", "target", "current_version"}),
    "prepare_download": frozenset({"output_dir"}),
    "download": frozenset({"approval_id", "confirmation_token", "approved"}),
}
_GRANTS = HttpActionGrantStore(ttl_seconds=300, max_grants=8)
_LOCK = threading.RLock()
# La oferta verificada vive en memoria del host: ni se persiste ni se reutiliza tras un reinicio.
_HELD_TTL_SECONDS = 1800.0
_HELD_MAX = 8
_SPACE_MARGIN = 64 * 1024 * 1024


class _Refused(ValueError):
    """Rechazo con codigo estable; nunca arrastra texto de la red ni rutas del usuario."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Prepared:
    grant_id: str
    digest: str
    directory: Path


@dataclass
class _Held:
    repository: str
    offer: ReleaseOffer
    created: float
    prepared: _Prepared | None = None


_HELD: dict[str, _Held] = {}
_BUSY: set[str] = set()

# ValueError del canal -> codigo estable. El texto exacto lo fija nexo/updater.py y lo cubre
# tests/test_bridge_release_channel.py: si cambia, esa prueba falla en vez de degradar el mensaje.
_VALUE_REASONS: tuple[tuple[str, str], ...] = (
    ("repositorio GitHub invalido", "invalid_repository"),
    ("target de release invalido", "unsupported_target"),
    ("formato de release invalido", "unsupported_format"),
    ("version de release invalida", "invalid_version"),
    ("release estable publicado", "no_stable_release"),
    ("sin artefacto unico", "asset_missing"),
    ("SHA-256 o tamano del instalador no coincide", "checksum_mismatch"),
    ("SHA-256 de GitHub no coincide", "checksum_mismatch"),
    ("SHA-256 del instalador ausente", "checksum_missing"),
    ("excede el limite de descarga", "download_limit"),
    ("tiempo de descarga agotado", "download_limit"),
    ("directorio de descarga con enlace", "destination_link"),
    ("bloqueado por privacy_strict", "privacy_strict"),
)


def _start(task: Callable[[], None]) -> None:
    """Hilo propio: la red no ocupa la cola diferida de la conversacion. Las pruebas lo sustituyen."""

    threading.Thread(target=task, name="nexo-release-channel", daemon=True).start()


def _new_channel(repository: str) -> GitHubReleaseChannel:
    """Unico punto que construye el canal (y su sesion HTTP); las pruebas inyectan una sesion falsa aqui."""

    return GitHubReleaseChannel(repository)


def _reason(exc: BaseException) -> str:
    if isinstance(exc, _Refused):
        return exc.code
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
        if status == 404:
            return "repository_not_found"
        if status in {403, 429}:
            return "rate_limited"
        return "server_error" if isinstance(status, int) and status >= 500 else "http_rejected"
    # RequestException hereda de OSError: debe evaluarse antes que el caso de disco.
    if isinstance(exc, requests.RequestException):
        return "network_unreachable"
    if isinstance(exc, FileExistsError):
        return "destination_exists"
    if isinstance(exc, OSError):
        return "insufficient_space" if exc.errno == errno.ENOSPC else "destination_unwritable"
    if isinstance(exc, ValueError):
        text = str(exc)
        for needle, code in _VALUE_REASONS:
            if needle in text:
                return code
        return "release_rejected"
    return "failed"


def _candidate(held: _Held) -> dict[str, Any]:
    """Solo lo que el usuario necesita ver; la URL de descarga la retiene el host."""

    offer = held.offer
    return {
        "repository": held.repository,
        "version": offer.version,
        "release_url": offer.release_url,
        "asset_name": offer.asset_name,
        "size": offer.size,
        "sha256": offer.sha256,
        "target": offer.target,
    }


def _result(
    operation: str,
    status: str,
    *,
    reason: str | None = None,
    candidate: dict[str, Any] | None = None,
    destination: str | None = None,
    download: dict[str, Any] | None = None,
    grant: Mapping[str, object] | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    return {
        "operation": operation,
        "status": status,
        "reason": reason,
        "candidate": candidate,
        "destination": destination,
        "download": download,
        "approval_id": grant["grant_id"] if grant else None,
        "confirmation_token": token if grant else None,
        "expires_at": grant["expires_at"] if grant else None,
    }


def _validated(request: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    operation = request.get("operation")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ValueError("Operacion de actualizaciones invalida")
    if set(request) - _COMMON - _FIELDS[operation]:
        raise ValueError("Campos de actualizaciones no admitidos")
    args = {key: value for key, value in request.items() if key in _FIELDS[operation]}
    if _REQUIRED[operation] - set(args):
        raise ValueError("Faltan campos de actualizaciones")
    for key, value in args.items():
        if key == "approved":
            if type(value) is not bool:
                raise ValueError("Confirmacion de descarga invalida")
        elif not isinstance(value, str) or len(value) > 4096:
            raise ValueError("Campo de actualizaciones invalido")
    return operation, args


def _prune() -> None:
    now = time.monotonic()
    with _LOCK:
        for key, held in tuple(_HELD.items()):
            if now - held.created > _HELD_TTL_SECONDS:
                _HELD.pop(key)


def _held(conversation: str) -> _Held:
    _prune()
    with _LOCK:
        held = _HELD.get(conversation)
    if held is None:
        raise _Refused("no_candidate")
    return held


def _digest(conversation: str, held: _Held, directory: Path) -> str:
    return http_action_digest(
        action_kind=_KIND,
        argv=[conversation, held.repository, json.dumps(held.offer.to_dict(), sort_keys=True), str(directory)],
    )


def _confirmation(held: _Held) -> str:
    return f"download {held.offer.version}"


def _normalized(token: str) -> str:
    return " ".join(token.split()).lower()


def _check(context: RequestContext, args: dict[str, Any]) -> dict[str, Any]:
    package_format = args.get("package_format", "")
    target = args["target"]
    if package_format not in {"", "deb"} or (package_format and not str(target).startswith("linux-")):
        raise _Refused("unsupported_format")
    try:
        # Antes de tocar la red: la version instalada es la que decide si hay novedad.
        _version_tuple(args["current_version"])
    except ValueError:
        raise _Refused("invalid_version") from None
    with _LOCK:
        # Una comprobacion nueva sustituye al candidato anterior, incluso si esta falla.
        _HELD.pop(context.conversation_id, None)
    if is_privacy_strict():
        raise _Refused("privacy_strict")
    channel = _new_channel(args["repository"])
    offer = channel.check(args["current_version"], target, package_format=package_format)
    if offer is None:
        return _result("check", "current")
    held = _Held(args["repository"], offer, time.monotonic())
    with _LOCK:
        while len(_HELD) >= _HELD_MAX:
            _HELD.pop(next(iter(_HELD)))
        _HELD[context.conversation_id] = held
    return _result("check", "available", candidate=_candidate(held))


def _directory(value: str, held: _Held) -> Path:
    if (
        not value
        or any(ord(char) < 32 for char in value)
        or value.startswith(("\\\\", "//"))
        or not Path(value).is_absolute()
    ):
        raise _Refused("invalid_destination")
    directory = Path(os.path.abspath(value))
    if not directory.is_dir():
        raise _Refused("invalid_destination")
    if any(is_link_or_reparse_point(item) for item in (directory, *directory.parents)):
        raise _Refused("destination_link")
    if not os.access(directory, os.W_OK):
        raise _Refused("destination_unwritable")
    if os.path.lexists(directory / held.offer.asset_name):
        raise _Refused("destination_exists")
    try:
        free = shutil.disk_usage(directory).free
    except OSError:
        raise _Refused("destination_unwritable") from None
    if free < held.offer.size + _SPACE_MARGIN:
        raise _Refused("insufficient_space")
    return directory


def _prepare(context: RequestContext, args: dict[str, Any]) -> dict[str, Any]:
    held = _held(context.conversation_id)
    directory = _directory(args["output_dir"], held)
    digest = _digest(context.conversation_id, held, directory)
    grant = _GRANTS.issue(action_kind=_KIND, action_digest=digest)
    with _LOCK:
        held.prepared = _Prepared(str(grant["grant_id"]), digest, directory)
    return _result(
        "prepare_download",
        "approval_required",
        candidate=_candidate(held),
        destination=str(directory),
        grant=grant,
        token=_confirmation(held),
    )


def _download(context: RequestContext, args: dict[str, Any]) -> dict[str, Any]:
    held = _held(context.conversation_id)
    prepared = held.prepared
    if (
        prepared is None
        or args["approval_id"] != prepared.grant_id
        or _normalized(args["confirmation_token"]) != _normalized(_confirmation(held))
    ):
        # Un dato incorrecto no quema la aprobacion vigente: caduca por TTL o se sustituye al elegir carpeta.
        raise _Refused("approval_invalid")
    with _LOCK:
        # Un solo intento por aprobacion: tras redimir (o fallar) hay que volver a elegir carpeta.
        held.prepared = None
    accepted, _ = _GRANTS.redeem(grant_id=prepared.grant_id, action_kind=_KIND, action_digest=prepared.digest)
    if not accepted:
        raise _Refused("approval_invalid")
    if not args["approved"]:
        return _result("download", "cancelled", candidate=_candidate(held))
    if is_privacy_strict():
        raise _Refused("privacy_strict")
    path = _new_channel(held.repository).download(held.offer, prepared.directory)
    with _LOCK:
        _HELD.pop(context.conversation_id, None)
    return _result(
        "download",
        "downloaded",
        candidate=_candidate(held),
        download={"path": str(path), "sha256": held.offer.sha256, "size": held.offer.size},
    )


_STEPS: Mapping[str, Callable[[RequestContext, dict[str, Any]], dict[str, Any]]] = {
    "check": _check,
    "prepare_download": _prepare,
    "download": _download,
}


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    operation, args = _validated(request)

    def run() -> None:
        conversation = context.conversation_id
        try:
            with _LOCK:
                if conversation in _BUSY:
                    raise _Refused("busy")
                _BUSY.add(conversation)
            try:
                result = _STEPS[operation](context, args)
            finally:
                with _LOCK:
                    _BUSY.discard(conversation)
        except Exception as exc:  # noqa: BLE001 - fallo en cerrado: solo un codigo, nunca el texto de la red
            result = _result(operation, "failed", reason=_reason(exc))
        context.emit(
            {
                "type": "release.channel.result",
                "id": context.request_id,
                "conversation_id": conversation,
                "result": result,
            }
        )

    _start(run)


def handlers() -> dict[str, RequestHandler]:
    return {"release.channel": handle}


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"release_channel": 1} if registry.get("release.channel") is handle else {}
