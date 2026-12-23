"""Gate de licencia ``cloud_profiles`` compartido por HTTP, bridge, CLI y TUI (NEXO-2a4.21)."""

from __future__ import annotations

# Codigo estable de ``ModelTarget.blocker`` para un target cloud sin licencia: el renderer lo traduce (es/en).
CLOUD_LICENSE_BLOCKER = "license:cloud_profiles"


def cloud_profiles_block_reason() -> str:
    """Devuelve el motivo de bloqueo o ``""`` si cambiar a un perfil cloud esta permitido.

    Sin enforcement activo nunca bloquea (uso Free sin licencia intacto).
    """
    from nexo.licensing import LicenseGate

    allowed, reason = LicenseGate().check_feature("cloud_profiles")
    return "" if allowed else (reason or "feature no disponible: cloud_profiles")
