"""Cada tema arranca en proceso limpio: NEXO_THEME se lee al importar la app."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request):
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_shell"],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": request.param,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("CONTRAST_REPORT="))
    )
    return report


def test_texto_y_controles_montados_cumplen_aa(mounted_report):
    failures = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


@pytest.mark.parametrize("theme", ("dark", "light"))
def test_dock_productivo_en_tres_tamanos_y_diff_modal(theme):
    """El dock real, sin scroll para rescatar botones, en procesos por tema."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "unittest",
            "tests.test_terminal_bridge_approvals.BridgeApprovalTests.test_dock_resiste_historial_largo_y_varios_pendientes_con_aa",
            "tests.test_terminal_bridge_approvals.BridgeApprovalTests.test_diff_completo_numerado_inerte_y_token_humano_con_atajos",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": theme,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
