"""Etapas del turno que invalidan el borrador transmitido por el bridge."""

# Al regenerar la respuesta, los tokens del borrador anterior dejan de ser validos.
DRAFT_RESET_STAGES = frozenset({"model", "revise", "adversarial"})
