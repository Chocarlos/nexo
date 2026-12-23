"""Confirmaciones de politicas ligadas a sesion, estado previo y cambio exacto."""

from __future__ import annotations

import hashlib
import json
import threading
import weakref
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.file_lock import exclusive_file_lock
from nexo.http_handlers.http_action_grants import HttpActionGrantStore

FIELDS = frozenset({"prepare", "approval_id", "confirmation_token"})
_LOCK = threading.RLock()
_GRANTS = HttpActionGrantStore(ttl_seconds=120, max_grants=32)
_OWNERS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


@contextmanager
def settings_lock(data_root: Path) -> Iterator[None]:
    """Mantiene unidos el estado observado, el grant y la escritura durable."""
    with _LOCK, exclusive_file_lock(data_root / "settings-confirmation.lock"):
        yield


def confirm_settings(
    session: Any,
    operation: str,
    request: Mapping[str, Any],
    *,
    binding: object,
    token: str,
) -> dict[str, object] | None:
    """Emite un plan o consume su grant. El llamador mantiene settings_lock hasta guardar."""
    owner = _OWNERS.get(session)
    if owner is None:
        owner = uuid4().hex
        _OWNERS[session] = owner
    digest = hashlib.sha256(json.dumps([owner, binding], sort_keys=True).encode()).hexdigest()
    if request.get("prepare") is True:
        if "approval_id" in request or "confirmation_token" in request:
            raise ValueError("Preparar el cambio no admite una confirmacion previa")
        grant = _GRANTS.issue(action_kind=operation, action_digest=digest)
        return {"approval_id": grant["grant_id"], "confirmation_token": token}
    approval = request.get("approval_id")
    if "prepare" in request or not isinstance(approval, str) or request.get("confirmation_token") != token:
        raise ValueError("El cambio requiere preparar y confirmar el plan")
    accepted, _ = _GRANTS.redeem(grant_id=approval, action_kind=operation, action_digest=digest)
    if not accepted:
        raise ValueError("El plan de cambio caduco o el estado cambio")
    return None
