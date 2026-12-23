from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexo.http_handlers.report_payloads import (
    dream_status_payload,
    mission_timeline,
    serve_mission_report,
)


class _FakeStore:
    def __init__(self, jobs_dir: Path) -> None:
        self.jobs_dir = jobs_dir


class _FakeRuntime:
    def __init__(self, jobs_dir: Path) -> None:
        self.job_store = _FakeStore(jobs_dir)
        self.conflicts: list = []

    def list_conflicts(self, job_id: str = "") -> list:
        return self.conflicts


class _FakeHandler:
    def __init__(self, jobs_dir: Path) -> None:
        self.runtime = _FakeRuntime(jobs_dir)
        self.responses: list = []

    def _json(self, code: int, payload: object) -> None:
        self.responses.append(("json", code, payload))

    def _text(self, code: int, content: str, *, content_type: str = "") -> None:
        self.responses.append(("text", code, content, content_type))


def _job(**artifacts) -> SimpleNamespace:
    return SimpleNamespace(
        job_id="job1",
        status="completed",
        execution_trace=artifacts.pop("execution_trace", []),
        artifacts=artifacts,
    )


class ServeMissionReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data_dir = Path(tempfile.mkdtemp())
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir()
        self.reports_root = self.data_dir / "reports"
        self.reports_root.mkdir()
        self.handler = _FakeHandler(self.jobs_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def test_missing_report_dir_returns_404(self) -> None:
        serve_mission_report(self.handler, _job(), "")
        kind, code, payload = self.handler.responses[0]
        self.assertEqual((kind, code), ("json", 404))
        self.assertIn("report not found", payload["error"])

    def test_report_dir_outside_reports_root_is_rejected(self) -> None:
        # Defensa de seguridad: un report_dir FUERA de reports/ -> 404, no se sirve.
        outside = self.data_dir / "sneaky"
        outside.mkdir()
        serve_mission_report(self.handler, _job(mission_report_dir=str(outside)), "")
        kind, code, payload = self.handler.responses[0]
        self.assertEqual((kind, code), ("json", 404))
        self.assertIn("outside allowed directory", payload["error"])

    def test_missing_target_file_returns_404(self) -> None:
        report_dir = self.reports_root / "job1"
        report_dir.mkdir()
        serve_mission_report(self.handler, _job(mission_report_dir=str(report_dir)), "")
        kind, code, payload = self.handler.responses[0]
        self.assertEqual((kind, code), ("json", 404))
        self.assertIn("report not found", payload["error"])

    def test_serves_json_report_redacted(self) -> None:
        report_dir = self.reports_root / "job1"
        report_dir.mkdir()
        (report_dir / "report.json").write_text('{"ok": true, "token": "ghp_SHOULDREDACT12345"}', encoding="utf-8")
        serve_mission_report(self.handler, _job(mission_report_dir=str(report_dir)), "format=json")
        kind, code, content, ctype = self.handler.responses[0]
        self.assertEqual((kind, code), ("text", 200))
        self.assertIn("application/json", ctype)
        self.assertNotIn("ghp_SHOULDREDACT12345", content)

    def test_serves_markdown_report(self) -> None:
        report_dir = self.reports_root / "job1"
        report_dir.mkdir()
        (report_dir / "report.md").write_text("# Reporte\nok\n", encoding="utf-8")
        serve_mission_report(self.handler, _job(mission_report_dir=str(report_dir)), "format=md")
        kind, code, content, ctype = self.handler.responses[0]
        self.assertEqual((kind, code), ("text", 200))
        self.assertIn("text/markdown", ctype)
        self.assertIn("Reporte", content)

    def test_report_dir_derived_from_report_path(self) -> None:
        report_dir = self.reports_root / "job1"
        report_dir.mkdir()
        (report_dir / "report.json").write_text("{}", encoding="utf-8")
        # Sin mission_report_dir, se deriva del parent de mission_report_path.
        serve_mission_report(self.handler, _job(mission_report_path=str(report_dir / "report.json")), "")
        kind, code = self.handler.responses[0][0], self.handler.responses[0][1]
        self.assertEqual((kind, code), ("text", 200))


class DreamStatusPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data_dir = Path(tempfile.mkdtemp())
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir()
        self.handler = _FakeHandler(self.jobs_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def test_unavailable_when_no_state_files(self) -> None:
        payload = dream_status_payload(self.handler)
        self.assertFalse(payload["available"])
        self.assertTrue(payload["enabled"])

    def test_parses_state_files_with_redaction(self) -> None:
        (self.data_dir / "reflections.jsonl").write_text('{"a":1}\n\n{"b":2}\n', encoding="utf-8")
        (self.data_dir / "dream_state.md").write_text("resumen token=ghp_REDACTME999\n", encoding="utf-8")
        (self.data_dir / "meta_reflection.json").write_text(
            json.dumps(
                {
                    "generated_at": "2026-07-06T00:00:00Z",
                    "module_risk_adjustments": [{"path": "app/x.py", "score": 5}],
                    "pattern_lines": ["preferencia: usar tabs", "otra cosa"],
                }
            ),
            encoding="utf-8",
        )

        payload = dream_status_payload(self.handler)

        self.assertTrue(payload["available"])
        self.assertEqual(payload["patterns_count"], 2)  # solo lineas no vacias
        self.assertNotIn("ghp_REDACTME999", payload["summary"])
        self.assertEqual(payload["module_risk_changes"][0]["path"], "app/x.py")
        self.assertEqual(payload["preferences_detected"], ["preferencia: usar tabs"])

    def test_malformed_meta_json_is_tolerated(self) -> None:
        (self.data_dir / "meta_reflection.json").write_text("{no es json", encoding="utf-8")
        payload = dream_status_payload(self.handler)
        # available True (el archivo existe) pero sin campos parseados, sin romper.
        self.assertTrue(payload["available"])
        self.assertEqual(payload["last_run"], "")


class MissionTimelineTests(unittest.TestCase):
    def test_timeline_redacts_events_and_includes_conflicts(self) -> None:
        handler = _FakeHandler(Path(tempfile.mkdtemp()) / "jobs")
        handler.runtime.conflicts = [{"a": 1}]
        job = _job(
            ask_user_history=["q1"],
            execution_trace=[
                {"event_type": "job_started", "reason": "token=ghp_LEAK12345", "metadata": {"k": "v"}},
            ],
        )
        result = mission_timeline(handler, job)
        self.assertEqual(result["job_id"], "job1")
        self.assertEqual(len(result["events"]), 1)
        self.assertNotIn("ghp_LEAK12345", result["events"][0]["reason"])
        self.assertEqual(result["ask_user_history"], ["q1"])
        self.assertEqual(len(result["conflicts"]), 1)


if __name__ == "__main__":
    unittest.main()
