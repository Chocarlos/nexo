"""Higiene de skips/xfails del gate (NX): impide skips nuevos no justificados.

Politica:
- CERO xfail: la deuda de "fallos esperados" no se oculta; un test roto se
  arregla o se borra, nunca se marca xfail.
- CERO skips arbitrarios: no `@pytest.mark.skip` incondicional ni `pytest.skip()`
  a nivel de sentencia. Los unicos skips permitidos son CONDICIONALES por SO o
  dependencia opcional (skipUnless/skipIf/skipTest en un except de capacidad),
  y solo en los modulos de la allowlist. Un modulo nuevo que introduzca un skip
  fuera de la allowlist ROMPE este gate -> fuerza revision.

Los 2 skips de symlink (test_inventory_hardening, test_plugin_loader) son
OS-privilege-gated en Windows sin Developer Mode; corren en Linux CI / Windows
con symlink habilitado. Estan en la allowlist como skips legitimos.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

# Modulos con skips condicionales legitimos (OS-gated o dep-opcional-gated).
_SKIP_ALLOWLIST = {
    "test_code_graph.py",  # networkx opcional
    "test_code_graph_ts.py",  # tree-sitter opcional (extra [graph-ts]; declarado en dev, asi que el CI no salta)
    "test_lsp_multilang.py",  # PyYAML opcional
    "test_terminal_face_app.py",  # extra [tui]/textual opcional
    "test_terminal_bridge_client.py",  # extra [tui]/textual opcional (pruebas Pilot del modo bridge)
    "test_terminal_turn_control.py",  # extra [tui]/textual opcional (Detener y exclusividad del turno)
    "test_terminal_bridge_approvals.py",  # extra [tui]/textual opcional (tarjeta inline de aprobaciones por bridge)
    "test_textual_pilot_utils.py",  # extra [tui]/textual opcional (base PilotTestCase)
    "test_inventory_hardening.py",  # symlink OS-privilege-gated
    "test_plugin_loader.py",  # symlink OS-privilege-gated
    "test_local_observer.py",  # Windows-only (skip en Linux)
    "test_windows_path_resolution.py",  # Windows-only (skip en Linux)
    "test_workspace_locks_hardening.py",  # primitivo de lock OS-dependiente
    "test_credentials_optin.py",  # backend seguro OS-dependiente (DPAPI/keyring)
    "test_git_workflow.py",  # symlink de directorio OS-privilege-gated (probe PR2 de worktrees)
    "test_informe25_git_hardening.py",  # rig del vector fsmonitor/textconv depende del git del SO (control dinamico; informe #25 1.4)
    "test_repo_hygiene.py",  # requiere checkout git (no aplica a sdist extraido)
    "test_public_manifest.py",  # partes con git; el arbol publico exportado no tiene .git
    "test_conversation_attachments.py",  # regresion POSIX no aplicable en Windows
    "test_extras_document_conversion.py",  # flags de spawn Windows-only (la variante POSIX corre en todas)
    "test_desktop_unsigned_release_outdir.py",  # mayusculas Windows-only y symlink OS-privilege-gated
    "test_desktop_release_signing.py",  # ExeProductVersionTests usa API de recursos PE Windows; resto corre en todos los SO
    "test_ola6_os_sandbox.py",  # Job Objects (Windows) y traduccion de rutas de unidad; el resto corre en todos los SO
    "test_ola6_real_tier.py",  # aceptacion contra un tier real (Docker/WSL2/bubblewrap); se omite si la maquina no tiene
    "test_tool_observation_hints.py",  # tomllib llega con 3.11 y tree-sitter es el extra [graph-ts]
    "test_workspace_diff.py",  # symlink OS-privilege-gated (mismo caso que test_inventory_hardening)
    "test_hooks_governed.py",  # POSIX-only (.sh y O_NOFOLLOW; skip en Windows)
}

_XFAIL_RE = re.compile(r"mark\.xfail|pytest\.xfail\s*\(")
_UNCONDITIONAL_SKIP_RE = re.compile(r"@(?:pytest\.)?mark\.skip\b(?!if|_unless)|(?<![.\w])pytest\.skip\s*\(")
_ANY_SKIP_RE = re.compile(r"skipUnless|skipIf|skipTest|mark\.skip|pytest\.skip\s*\(")


class SkipHygieneTests(unittest.TestCase):
    def _test_files(self) -> list[Path]:
        return sorted(p for p in TESTS_DIR.glob("test_*.py") if p.name != "test_skip_hygiene.py")

    def test_no_xfail_anywhere(self) -> None:
        offenders = [p.name for p in self._test_files() if _XFAIL_RE.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(offenders, [], f"xfail no permitido (arregla o borra el test): {offenders}")

    def test_no_unconditional_skip(self) -> None:
        offenders: list[str] = []
        for path in self._test_files():
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if _UNCONDITIONAL_SKIP_RE.search(line):
                    offenders.append(f"{path.name}:{i}")
        self.assertEqual(offenders, [], f"skip incondicional no permitido: {offenders}")

    def test_skips_only_in_allowlisted_modules(self) -> None:
        offenders = [
            p.name
            for p in self._test_files()
            if _ANY_SKIP_RE.search(p.read_text(encoding="utf-8")) and p.name not in _SKIP_ALLOWLIST
        ]
        self.assertEqual(
            offenders,
            [],
            "modulos con skips fuera de la allowlist (deben ser OS/dep-gated y revisarse): " + str(offenders),
        )


if __name__ == "__main__":
    unittest.main()
