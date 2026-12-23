"""Identidad canonica compartida para decisiones de aprobacion del bridge."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def approval_fingerprint(payload: dict[str, Any]) -> str:
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()
