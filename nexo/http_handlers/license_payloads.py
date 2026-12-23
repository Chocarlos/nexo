from __future__ import annotations

import json

from nexo.licensing import default_license_service


def license_status_payload() -> dict[str, object]:
    return default_license_service().status().to_dict()


def license_activation_payload() -> dict[str, object]:
    return default_license_service().activation_request()


def import_license_payload(body: dict[str, object]) -> dict[str, object]:
    raw_license = body.get("license")
    if isinstance(raw_license, dict):
        raw_license = json.dumps(raw_license, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if not isinstance(raw_license, str) or not raw_license.strip():
        raise ValueError("license requerido")
    return default_license_service().import_license_text(raw_license).to_dict()


def clear_license_payload(body: dict[str, object]) -> dict[str, object]:
    token = body.get("confirmation_token") or body.get("token") or ""
    if not isinstance(token, str):
        raise ValueError("confirmation_token debe ser string")
    return default_license_service().clear_license(token)
