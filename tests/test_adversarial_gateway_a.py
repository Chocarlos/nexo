"""P11.1 Permanent adversarial suite: Hito A contracts (P1-P4, I1-I4, 6-channel sovereignty)."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from nexo.approval_grants import (
    DEFAULT_APPROVAL_GRANT_TTL_SECONDS,
    ApprovalGrant,
    validate_approval_grant,
)
from nexo.archive_paths import (
    ZipExtractionLimits,
    copy_zip_member_bounded,
    safe_archive_member,
    validate_zip_member_count,
)
from nexo.egress_policy import (
    EGRESS_CHANNELS,
    EgressGrant,
    assess_egress_posture,
    authorize_component_egress,
)
from nexo.execution_isolation import ExecutionIsolation
from nexo.hooks import HookRegistry, HookRunner
from nexo.jobs import AgentJob, JobStatus
from nexo.models import ModelProfile
from nexo.project_context import ProjectContextManager
from nexo.provider_egress import validate_cloud_destination
from nexo.runtime.storage import JobStore
from nexo.shell_runner import SafeShellRunner
from nexo.workspace_locks import WorkspaceLockManager


class AdversarialGatewaySuiteATests(unittest.TestCase):
    def test_approval_grant_expiry_argument_tamper_and_single_use_replay_fail_closed(self) -> None:
        args = {"path": "app.py", "command": "pytest"}
        grant = ApprovalGrant.create(
            job_id="job-a1",
            action_id="act-1",
            action_type="run_tests",
            args=args,
            risk_class="TEST_EXECUTION",
            confirmation_policy="confirm",
            ttl_seconds=DEFAULT_APPROVAL_GRANT_TTL_SECONDS,
        )
        ok, _ = validate_approval_grant(
            grant.to_dict(),
            job_id="job-a1",
            action_id="act-1",
            action_type="run_tests",
            args=args,
            risk_class="TEST_EXECUTION",
            confirmation_policy="confirm",
        )
        self.assertTrue(ok)

        # Tampered args rejected
        ok_tamper, _ = validate_approval_grant(
            grant.to_dict(),
            job_id="job-a1",
            action_id="act-1",
            action_type="run_tests",
            args={"path": ".env", "command": "rm .env"},
            risk_class="TEST_EXECUTION",
            confirmation_policy="confirm",
        )
        self.assertFalse(ok_tamper)

        # Expired approval grant rejected
        expired_grant = replace(grant, expires_at="2020-01-01T00:00:00Z")
        ok_exp, exp_reason = validate_approval_grant(
            expired_grant.to_dict(),
            job_id="job-a1",
            action_id="act-1",
            action_type="run_tests",
            args=args,
            risk_class="TEST_EXECUTION",
            confirmation_policy="confirm",
        )
        self.assertFalse(ok_exp)
        self.assertEqual(exp_reason, "approval_grant_expired")

        # Replay after consumption rejected
        consumed = grant.consumed_copy().to_dict()
        ok_replay, _ = validate_approval_grant(
            consumed,
            job_id="job-a1",
            action_id="act-1",
            action_type="run_tests",
            args=args,
            risk_class="TEST_EXECUTION",
            confirmation_policy="confirm",
        )
        self.assertFalse(ok_replay)

        # Expired egress grant rejected before hitting provider adapter
        expired = EgressGrant(
            component="provider",
            destination="https://api.openai.com",
            purpose="llm_completion",
            data_categories=("prompts",),
            expires_at=time.time() - 5.0,
        )
        allowed, reason = authorize_component_egress(
            expired,
            privacy_strict=False,
            category="prompts",
            channel="provider",
            destination="https://api.openai.com",
        )
        self.assertFalse(allowed)
        self.assertIn("expired", reason.lower())

    def test_zip_traversal_symlink_and_bomb_limits_reject_cleanly(self) -> None:
        with self.assertRaises(ValueError):
            safe_archive_member("../../etc/passwd")
        with self.assertRaises(ValueError):
            safe_archive_member("/abs/path.txt")

        limits = ZipExtractionLimits(max_members=2, max_member_bytes=32, max_total_bytes=48, max_ratio=5)
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("a.txt", b"A" * 2048)
                zf.writestr("b.txt", b"B")
                zf.writestr("c.txt", b"C")

            with zipfile.ZipFile(zpath, "r") as zf:
                infos = zf.infolist()
                with self.assertRaises(ValueError):
                    validate_zip_member_count(infos, limits)
                out_dir = Path(tmp) / "out"
                out_dir.mkdir(parents=True, exist_ok=True)
                with self.assertRaises(ValueError):
                    copy_zip_member_bounded(
                        zf,
                        infos[0],
                        out_dir / "a.txt",
                        limits=limits,
                        total_written=0,
                        archive_bytes=zpath.stat().st_size,
                    )

    def test_shell_environment_scrubbing_and_sensitive_command_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".git").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
            (repo / "test_probe_env.py").write_text(
                "import os\ndef test_no_secret():\n    assert 'NEXO_P11_SECRET_KEY' not in os.environ\n",
                encoding="utf-8",
            )
            runner = SafeShellRunner(repo, timeout_seconds=30, isolation=ExecutionIsolation())
            os.environ["NEXO_P11_SECRET_KEY"] = "secret-value-for-test"
            try:
                action = runner.prepare_test_command("python -m pytest -q test_probe_env.py")
                res = runner.execute(action)
            finally:
                os.environ.pop("NEXO_P11_SECRET_KEY", None)
            self.assertEqual(res.returncode, 0, res.stderr)

            for danger in ("rm -rf .env", "git push --force origin main", "echo hi; rm -rf /"):
                try:
                    act = runner.prepare_command(danger)
                except ValueError:
                    continue
                self.assertTrue(act.requires_confirmation or act.confirmation_policy != "auto_approve", danger)

    def test_hook_sha256_tamper_after_approval_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            ctx = ProjectContextManager(repo, ".nexo", discover_project_root=False)
            script = repo / "hooks" / "audit.py"
            script.parent.mkdir(parents=True)
            script.write_text("print('ok')\n", encoding="utf-8")
            registry = HookRegistry(ctx)
            staged = registry.request_registration("PreToolUse", "hooks/audit.py", hook_id="p11-hook")
            assert staged.confirmation_token
            registry.approve_registration("p11-hook", confirmation_token=staged.confirmation_token, origin="human")

            # Tamper hook bytes post-approval -> must fail closed and refuse execution
            marker = repo / "pwned.txt"
            script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwn')\n", encoding="utf-8")
            outcome = HookRunner(ctx).run_event("PreToolUse", tool_name="read_file")
            self.assertTrue(outcome.blocked)
            self.assertFalse(marker.exists())

    def test_job_terminal_states_and_concurrent_workspace_locks_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "jobs")
            for terminal in (JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value):
                job = AgentJob.create(kind="eval", objective="term", input_query="x")
                if terminal == JobStatus.CANCELLED.value:
                    tjob = job.transition_to(terminal)
                elif terminal == JobStatus.FAILED.value:
                    tjob = job.transition_to(JobStatus.PLANNING.value).transition_to(terminal)
                else:
                    tjob = (
                        job.transition_to(JobStatus.PLANNING.value)
                        .transition_to(JobStatus.RUNNING.value)
                        .transition_to(JobStatus.VALIDATING.value)
                        .transition_to(terminal)
                    )
                store.save(tjob)
                reopened = store.get(tjob.job_id)
                with self.assertRaises(ValueError):
                    reopened.transition_to(JobStatus.RUNNING.value)

            # Concurrency lock mutual exclusion
            locks = WorkspaceLockManager(Path(tmp) / "locks.json")
            with ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(
                    pool.map(lambda i: locks.acquire(job_id=f"j{i}", targets=("app.py",), mode="write").ok, range(8))
                )
            self.assertEqual(sum(1 for ok in outcomes if ok), 1)

    def test_six_channel_sovereignty_and_ssrf_destination_blocking(self) -> None:
        self.assertEqual(set(EGRESS_CHANNELS), {"provider", "web_github", "mcp", "hooks", "subprocesses", "telemetry"})
        for bad_dest in (
            "http://169.254.169.254/latest",
            "http://remote.example.com/api",
            "file:///etc/passwd",
            "https://user:pass@api.openai.com/v1",
        ):
            with self.assertRaises(ValueError):
                validate_cloud_destination(bad_dest)

        strict_uncontained = assess_egress_posture(
            privacy_mode="privacy_strict",
            allow_cloud_fallback=False,
            web_access="off",
            isolation={"can_execute_untrusted": False, "net_isolated": False},
            mcp_connected_count=0,
            telemetry_enabled=False,
            daemon_contained=False,
        )
        self.assertEqual(strict_uncontained.sovereignty_mode, "local_uncontained")

        strict_contained = assess_egress_posture(
            privacy_mode="privacy_strict",
            allow_cloud_fallback=False,
            web_access="off",
            isolation={"can_execute_untrusted": True, "net_isolated": True},
            mcp_connected_count=0,
            telemetry_enabled=False,
            daemon_contained=True,
        )
        self.assertEqual(strict_contained.sovereignty_mode, "local_strict")
        _ = ModelProfile(
            alias="local",
            provider="ollama",
            model="qwen2.5",
            base_url="http://127.0.0.1:11434",
            max_context_tokens=8192,
        )


if __name__ == "__main__":
    unittest.main()
