"""Regresiones de la auditoría de seguridad 2026-06-24 (rama `pruebas`).

Cubre los 6 must-fix del informe Director Técnico, varios de los cuales NO estaban
cubiertos por la suite (ese fue parte del hallazgo):

- A1: `git diff --output=RUTA` / `-o` (escritura de fichero arbitrario auto-aprobada).
- A2: `git branch -D` (borrado destructivo clasificado READ_ONLY).
- B1: el fence de workspace solo estaba en ActionExecutor; ahora el patcher (chokepoint
  único) bloquea escrituras de operador sobre ficheros que otro job tiene write-locked.
- B2: `.git/hooks/*` escribible sin auto-elevación a confirm_strict.
- C1: salida cruda de tests fallidos persistida sin redactar en operational_memory.json.
- C2: el match-por-subcadena de _redact_job_payload dejaba crudos campos de texto inocentes.
- D1: el healthcheck cloud hacía egress autenticado ignorando ask_before_cloud.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexo.llm_providers.factory import ProviderRegistry
from nexo.operational_memory import OperationalMemory
from nexo.patcher import RepoPatcher, WorkspaceLockConflict
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import ProjectRiskPolicy
from nexo.runtime.storage import _redact_job_payload
from nexo.shell_runner import PendingAction, SafeShellRunner
from nexo.workspace_locks import WorkspaceLockManager

_SECRET = "sk-supersecret0123456789abcdef"


class _TmpRootMixin(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"secaudit-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


# --- A1 / A2: hardening de flags git en la ruta de lectura -------------------- #
class TestShellGitFlagHardening(_TmpRootMixin):
    def _runner(self) -> SafeShellRunner:
        return SafeShellRunner(self.root, timeout_seconds=5)

    def test_git_diff_output_flag_blocked(self) -> None:
        runner = self._runner()
        for command in (
            "git diff --output=../escape.txt",
            "git diff --output ../escape.txt",
            "git diff -o /tmp/escape.txt",
            r"git diff --no-index C:\Windows\win.ini README.md",
            r'git diff "--no-index" C:\Windows\win.ini README.md',
            r"git diff --NO-INDEX C:\Windows\win.ini README.md",
            r"git diff --no-index=1 C:\Windows\win.ini README.md",
        ):
            with self.assertRaises(ValueError):
                runner.prepare_command(command)

    def test_plain_git_diff_stays_read_only(self) -> None:
        # No-regresión: el diff normal sigue siendo auto-aprobado.
        self.assertFalse(self._runner().prepare_command("git diff").requires_confirmation)

    def test_execute_revalidates_no_index_on_manually_built_action(self) -> None:
        runner = self._runner()
        pending = PendingAction(
            description="manually assembled diff",
            argv=["git", "diff", "--no-index", r"C:\Windows\win.ini", "README.md"],
            cwd=str(self.root),
            requires_confirmation=False,
            risk_class="READ_ONLY",
            confirmation_policy="auto_approve",
        )
        with self.assertRaises(ValueError):
            runner.execute(pending)

    def test_git_branch_delete_requires_strict(self) -> None:
        runner = self._runner()
        for command in ("git branch -D victim", "git branch -d victim", "git branch -m old new"):
            pending = runner.prepare_command(command)
            self.assertEqual(pending.confirmation_policy, "confirm_strict")
            self.assertEqual(pending.confirmation_token, "git branch")

    def test_plain_git_branch_listing_stays_read_only(self) -> None:
        self.assertFalse(self._runner().prepare_command("git branch").requires_confirmation)


# --- B2: `.git/` interno se eleva a confirm_strict ---------------------------- #
class TestGitInternalPathSensitive(unittest.TestCase):
    def test_git_hooks_path_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".git/hooks/pre-commit"))
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".git/config"))

    def test_existing_sensitive_paths_unchanged(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".github/workflows/ci.yml"))
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".env"))

    def test_normal_source_path_not_sensitive(self) -> None:
        # No-regresión: `.github/` no debe colarse como `.git/`.
        self.assertFalse(ProjectRiskPolicy.is_sensitive_path("src/app.py"))
        self.assertFalse(ProjectRiskPolicy.is_sensitive_path(".github/CODEOWNERS"))


# --- C1: operational_memory redacta la firma de error ------------------------- #
class TestOperationalMemoryRedaction(_TmpRootMixin):
    def test_record_failure_redacts_secret(self) -> None:
        path = self.root / "operational_memory.json"
        memory = OperationalMemory(path)
        pattern = memory.record_failure(
            module_path="chatbot/x.py",
            error_signature=f"AssertionError: Authorization fallo con api_key={_SECRET}",
            successful_fix_summary=f"token={_SECRET}",
        )
        self.assertNotIn(_SECRET, pattern.error_signature)
        self.assertNotIn(_SECRET, pattern.successful_fix_summary)
        # Persistido: el secreto tampoco queda crudo en disco.
        self.assertNotIn(_SECRET, path.read_text(encoding="utf-8"))
        reloaded = OperationalMemory(path)
        for stored in reloaded.snapshot().failure_patterns:
            self.assertNotIn(_SECRET, stored.error_signature)


# --- C2: redacción de job payload por nombre exacto/sufijo, no subcadena ------ #
class TestJobPayloadRedaction(unittest.TestCase):
    def test_innocent_field_with_id_substring_is_redacted(self) -> None:
        # 'candidate' contiene la subcadena 'id' -> antes se persistía crudo.
        for field in ("candidate", "evidence", "valid_reason", "video_notes"):
            out = _redact_job_payload({field: f"api_key={_SECRET}"})
            self.assertNotIn(_SECRET, str(out[field]), f"campo {field!r} no redactado")

    def test_genuine_structural_fields_preserved_raw(self) -> None:
        raw = _redact_job_payload(
            {
                "job_id": "job_abc",
                "action_id": "act_123",
                "output_path": "src/a.py",
                "payload_digest": "deadbeef",
                "lock_token": "tok-xyz",
            }
        )
        self.assertEqual(raw["job_id"], "job_abc")
        self.assertEqual(raw["action_id"], "act_123")
        self.assertEqual(raw["output_path"], "src/a.py")
        self.assertEqual(raw["payload_digest"], "deadbeef")
        self.assertEqual(raw["lock_token"], "tok-xyz")

    def test_known_text_field_still_redacted(self) -> None:
        out = _redact_job_payload({"stdout": f"boom {_SECRET}"})
        self.assertNotIn(_SECRET, str(out["stdout"]))


# --- D1: el healthcheck cloud respeta ask_before_cloud ------------------------ #
class TestCloudHealthcheckGate(unittest.TestCase):
    @staticmethod
    def _registry(*, allow: bool, ask: bool, privacy: str = "") -> ProviderRegistry:
        settings = SimpleNamespace(
            model_privacy_mode=privacy,
            allow_cloud_fallback=allow,
            ask_before_cloud=ask,
        )
        return ProviderRegistry(model_registry=None, settings=settings)  # type: ignore[arg-type]

    def test_ask_before_cloud_blocks_healthcheck_egress(self) -> None:
        # allow_cloud_fallback=1 PERO ask_before_cloud=1 -> sin egress de healthcheck.
        self.assertFalse(self._registry(allow=True, ask=True)._cloud_healthcheck_allowed())

    def test_explicit_egress_allows_healthcheck(self) -> None:
        self.assertTrue(self._registry(allow=True, ask=False)._cloud_healthcheck_allowed())

    def test_privacy_strict_always_blocks(self) -> None:
        self.assertFalse(self._registry(allow=True, ask=False, privacy="privacy_strict")._cloud_healthcheck_allowed())

    def test_no_fallback_blocks(self) -> None:
        self.assertFalse(self._registry(allow=False, ask=False)._cloud_healthcheck_allowed())


# --- B1: el patcher bloquea escritura sobre fichero locked por otro job -------- #
class TestPatcherForeignLockFence(_TmpRootMixin):
    def _setup_patch(self) -> tuple[RepoPatcher, WorkspaceLockManager, object]:
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        context = ProjectContextManager(self.root, ".chatbot_data")
        patcher = RepoPatcher(context)
        mgr = WorkspaceLockManager.for_data_dir(self.root / ".chatbot_data")
        pending = patcher.extract("```python path=example.py\nprint('adios')\n```")
        assert pending is not None
        patcher.workspace_locks = mgr
        return patcher, mgr, pending

    def test_operator_write_blocked_when_other_job_holds_lock(self) -> None:
        patcher, mgr, pending = self._setup_patch()
        self.assertTrue(mgr.acquire(job_id="jobA", targets=("example.py",), mode="write").ok)
        # Ruta de operador (sin job_id) -> bloqueada por el lock ajeno.
        with self.assertRaises(WorkspaceLockConflict):
            patcher.apply(pending)
        # El fichero NO fue modificado (la verja corta antes del snapshot).
        self.assertEqual((self.root / "example.py").read_text(encoding="utf-8"), "print('hola')\n")

    def test_owner_job_can_write_its_own_locked_file(self) -> None:
        patcher, mgr, pending = self._setup_patch()
        self.assertTrue(mgr.acquire(job_id="jobA", targets=("example.py",), mode="write").ok)
        # El propio job (owner_job_id) NO se bloquea con su propio lock.
        applied = patcher.apply(pending, owner_job_id="jobA")
        self.assertIn("example.py", applied.applied_paths)

    def test_no_lock_manager_keeps_previous_behavior(self) -> None:
        # Dormante sin lock manager cableado: apply funciona como antes.
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        context = ProjectContextManager(self.root, ".chatbot_data")
        patcher = RepoPatcher(context)
        pending = patcher.extract("```python path=example.py\nprint('adios')\n```")
        assert pending is not None
        applied = patcher.apply(pending)
        self.assertIn("example.py", applied.applied_paths)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
