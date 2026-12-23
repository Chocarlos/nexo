"""Ayuda de usuario (es/en) para los codigos tecnicos con que un job queda ``blocked``.

Solo presentacion: el runtime sigue guardando el codigo en ``blocked_reason``. La CLI y el
Desktop muestran el codigo y, debajo, esta explicacion con la accion recomendada. No existe un
comando ``/resume`` de chat: reanudar un job bloqueado solo esta expuesto en la API local
(``POST /missions/<id>/resume``), asi que la ayuda nombra esa via o volver a pedirlo.
"""

from __future__ import annotations

_HELP: dict[str, dict[str, str]] = {
    "action_intent_not_persisted": {
        "es": (
            "La accion no se ejecuto porque no se pudo guardar su intencion en disco; asi no se arriesga "
            "a repetirla despues. Accion recomendada: revisa el espacio y los permisos de disco; "
            "despues reanuda el trabajo con la API local (POST /missions/<id>/resume) o vuelve a pedirselo a Nexo."
        ),
        "en": (
            "The action did not run because its intent could not be saved to disk; this avoids repeating it "
            "later by mistake. Recommended action: check disk space and permissions, then resume the job "
            "through the local API (POST /missions/<id>/resume) or ask Nexo again."
        ),
    },
    "action_effect_ambiguous": {
        "es": (
            "No se sabe si esta accion llego a aplicarse antes de la interrupcion, asi que Nexo no la repite "
            "por su cuenta. Accion recomendada: revisa el resultado en tu proyecto; si no se aplico, "
            "reanuda el trabajo con la API local (POST /missions/<id>/resume) o vuelve a pedirselo a Nexo."
        ),
        "en": (
            "It is unclear whether this action was applied before the interruption, so Nexo does not repeat it "
            "on its own. Recommended action: check the result in your project; if it was not applied, "
            "resume the job through the local API (POST /missions/<id>/resume) or ask Nexo again."
        ),
    },
}


def blocked_help_text(reason: object, *, language: str = "es") -> str:
    """Explicacion y accion recomendada del codigo de bloqueo; ``""`` si no hay ayuda para ese motivo.

    El runtime puede anadir detalle tras ``:`` (``action_effect_ambiguous: write_file a1``): solo cuenta el codigo.
    """
    code = str(reason or "").split(":", 1)[0].strip()
    entry = _HELP.get(code)
    if entry is None:
        return ""
    return entry.get(language, entry["es"])
