from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("args,expected_exit", [(["--help"], 0), (["--version"], 0), (["doctor", "--invalid"], 2)])
def test_lightweight_cli_commands_do_not_load_engine(args: list[str], expected_exit: int) -> None:
    script = """
import contextlib, io, json, sys
from nexo import cli as main
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    try:
        main.main(json.loads(sys.argv[1]))
    except SystemExit as exc:
        code = exc.code
modules = ('nexo.core', 'nexo.app_factory', 'nexo.runtime', 'nexo.doctor', 'nexo.conversation_scope', 'nexo.licensing')
print(json.dumps({'exit': code, 'loaded': [name for name in modules if name in sys.modules]}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, json.dumps(args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert payload["exit"] == expected_exit
    assert payload["loaded"] == []


def test_legacy_main_exports_keep_runtime_identity() -> None:
    from nexo import cli as main
    from nexo.app_factory import build_diagnostic_runtime
    from nexo.core import ChatbotEngine

    assert main.ChatbotEngine is ChatbotEngine
    assert main.build_diagnostic_runtime is build_diagnostic_runtime


def test_status_engine_startup_does_not_import_networkx() -> None:
    # PJM#0260 (follow-up): `nexo status` es solo-consulta; construir su engine
    # no debe importar networkx. El grafo se materializa bajo demanda, asi que
    # un comando de consulta no paga el import si nunca lo usa. Aislamiento en
    # subproceso: en el proceso de pytest networkx puede estar ya importado.
    script = """
import contextlib, io, json, sys
from nexo import cli as main
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    try:
        main.main(["status", "--json"])
    except SystemExit:
        pass
print(json.dumps({"networkx_loaded": "networkx" in sys.modules}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert payload["networkx_loaded"] is False
