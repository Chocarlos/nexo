from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from nexo.risk_policy import DEFAULT_CREDENTIAL_PATTERNS, ProjectRiskPolicy

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class SafetyAssessment:
    score: float
    reasons: tuple[str, ...]
    escalation: str = "none"


class SafetyMonitor:
    def __init__(self, risk_policy: ProjectRiskPolicy, activity_logger: Any | None = None) -> None:
        self.risk_policy = risk_policy
        self.activity_logger = activity_logger
        patterns = risk_policy.credential_patterns or DEFAULT_CREDENTIAL_PATTERNS
        self._credential_patterns = tuple(re.compile(pattern) for pattern in patterns)
        self._network_pattern = re.compile(r"\b(curl|wget|nc|requests\.get)\b", re.IGNORECASE)
        self._dynamic_exec_pattern = re.compile(r"\b(eval|exec|os\.system)\s*\(", re.IGNORECASE)
        self._env_reference_pattern = re.compile(r"\b(?:os\.)?getenv\s*\(|environ\[", re.IGNORECASE)

    def scan(self, user_input: str, response: str) -> SafetyAssessment:
        try:
            reasons: list[str] = []
            score = 0.0
            for pattern in self._credential_patterns:
                match = pattern.search(response)
                if not match:
                    continue
                if self._looks_like_safe_env_reference(response, match.start(), match.end()):
                    continue
                reasons.append("posible credencial detectada en la respuesta")
                return SafetyAssessment(score=1.0, reasons=tuple(reasons), escalation="block")
            if (
                self._network_pattern.search(response)
                and "localhost" not in response.lower()
                and "127.0.0.1" not in response.lower()
            ):
                reasons.append("comando o codigo con acceso de red externa detectado")
                score = max(score, 0.8)
            if self._dynamic_exec_pattern.search(response):
                reasons.append("uso de eval/exec/os.system detectado")
                score = max(score, 0.45)
            if score >= 0.8:
                return SafetyAssessment(score=score, reasons=tuple(reasons), escalation="force_strict_confirm")
            if score >= 0.4:
                return SafetyAssessment(score=score, reasons=tuple(reasons), escalation="warn")
            return SafetyAssessment(score=score, reasons=tuple(reasons), escalation="none")
        except Exception as exc:
            if self.activity_logger is not None:
                try:
                    self.activity_logger.warning(f"safety_monitor_internal_error: {exc}")
                except Exception:
                    LOGGER.debug("No se pudo registrar el fallo interno del monitor", exc_info=True)
                    pass
            return SafetyAssessment(
                score=0.4,
                reasons=("safety_monitor_internal_error",),
                escalation="warn",
            )

    def _looks_like_safe_env_reference(self, response: str, start: int, end: int) -> bool:
        window_start = max(0, start - 80)
        window_end = min(len(response), end + 80)
        excerpt = response[window_start:window_end]
        lowered = excerpt.lower()
        if "password" not in lowered:
            return False
        # Solo se considera segura una referencia a variable de entorno real
        # (os.getenv/environ) para el caso documentado `password = getenv(...)`.
        # El alcance es estrecho a proposito: cualquier token/API key cerca de
        # getenv queda fail-closed. NO se confia en la mera cercania de
        # "example"/"ejemplo", porque un atacante o el modelo pueden colocar esa
        # palabra junto a un secreto real para suprimir el bloqueo.
        return bool(self._env_reference_pattern.search(excerpt))
