"""Precision del guard de afirmaciones operativas (aceptacion real de la Ola 8, PJM #0214).

Falso positivo: los subjuntivos de explicaciones tecnicas ("se evita que se ejecute duplicadamente") se leian como
"ejecute tests" y el guard mutilaba la respuesta. Falso negativo: una salida de comando inventada
("La salida del comando `ls /` es: ...") pasaba sin evidencia aunque el comando hubiera fallado.
"""

from pathlib import Path

import pytest

from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger

FAKE_LISTING = "La salida del comando `ls /` en el entorno actual es:\n```\nbin boot dev etc home usr var\n```"


@pytest.fixture
def ledger(tmp_path: Path) -> ToolEvidenceLedger:
    return ToolEvidenceLedger(tmp_path / "tool_evidence.jsonl")


@pytest.mark.parametrize(
    "text",
    [
        "Si la clave ya existe se evita que la operacion se ejecute duplicadamente.",
        "Cuando se aplique el parche se actualice la cache de resultados.",
        "Para que se revise el archivo hace falta el permiso de lectura.",
        "Conviene que el equipo analice las dependencias antes de cambiar el contrato.",
    ],
)
def test_subjunctive_in_explanations_is_not_an_operational_claim(text: str) -> None:
    decision = OperationalClaimGuard().validate(text, None)

    assert decision.allowed, decision.missing_claims
    assert decision.response == text  # la explicacion no se recorta


@pytest.mark.parametrize(
    "text",
    [
        "Ejecuté los tests y pasaron.",
        "Revisé src/app.py y encontré el error.",
        "Confirmo que ejecuté los tests de la suite.",  # un "que" previo no neutraliza una forma acentuada
        "He revisado el modulo de pagos.",
        "Revise src/app.py y encontre el error.",  # sin acento y sin clausula subordinada: sigue contando
    ],
)
def test_real_first_person_claims_without_evidence_are_still_blocked(text: str) -> None:
    decision = OperationalClaimGuard().validate(text, None)

    assert not decision.allowed, text


def test_invented_command_output_without_evidence_is_blocked() -> None:
    decision = OperationalClaimGuard().validate(FAKE_LISTING, None)

    assert not decision.allowed
    assert "bin boot dev etc" not in decision.response  # la salida inventada no llega al usuario


def test_command_output_is_blocked_when_the_command_failed(ledger: ToolEvidenceLedger) -> None:
    ledger.record_tool_result(
        tool_name="run_read_only_command",
        status="failed",
        ok=False,
        error="ejecutable no permitido",
        artifacts={"command": "ls /"},
    )

    decision = OperationalClaimGuard().validate(FAKE_LISTING, ledger)

    assert not decision.allowed
    assert "bin boot dev etc" not in decision.response


def test_command_output_is_allowed_when_a_command_really_ran(ledger: ToolEvidenceLedger) -> None:
    ledger.record_tool_result(
        tool_name="run_read_only_command",
        status="ok",
        ok=True,
        output="bin boot dev etc home usr var",
        artifacts={"command": "ls /"},
    )

    decision = OperationalClaimGuard().validate(FAKE_LISTING, ledger)

    assert decision.allowed, decision.missing_claims


def test_explaining_what_a_command_usually_prints_is_not_a_claim() -> None:
    decision = OperationalClaimGuard().validate(
        "La salida del comando ls suele ordenar los nombres alfabeticamente.", None
    )

    assert decision.allowed
