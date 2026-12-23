from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

from nexo.http_contracts import _safe_artifacts, _safe_conflict_payload
from nexo.redaction import redact_sensitive_text


def dream_status_payload(handler) -> dict:
    data_dir = handler.runtime.job_store.jobs_dir.parent
    dream_file = data_dir / "dream_state.md"
    meta_file = data_dir / "meta_reflection.json"
    reflections = data_dir / "reflections.jsonl"
    if not dream_file.exists() and not meta_file.exists() and not reflections.exists():
        return {
            "available": False,
            "reason": "Auto Dream no ha producido estado persistido todavia",
            "enabled": True,
        }
    last_run = ""
    patterns_count = 0
    summary = ""
    module_risk_changes: list[dict[str, object]] = []
    preferences: list[str] = []
    try:
        if reflections.exists():
            lines = reflections.read_text(encoding="utf-8", errors="replace").splitlines()
            patterns_count = len([line for line in lines if line.strip()])
    except OSError:
        pass
    try:
        if dream_file.exists():
            summary = redact_sensitive_text(dream_file.read_text(encoding="utf-8", errors="replace"), 1600)
    except OSError:
        summary = ""
    try:
        if meta_file.exists():
            payload = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(payload, dict):
                last_run = redact_sensitive_text(str(payload.get("generated_at", "")), 80)
                raw_risk = payload.get("module_risk_adjustments", [])
                if isinstance(raw_risk, list):
                    module_risk_changes = [
                        {
                            "path": redact_sensitive_text(str(item.get("path", "")), 240),
                            "score": item.get("score", 0),
                        }
                        for item in raw_risk[:20]
                        if isinstance(item, dict)
                    ]
                raw_patterns = payload.get("pattern_lines", [])
                if isinstance(raw_patterns, list):
                    preferences = [
                        redact_sensitive_text(str(item), 300)
                        for item in raw_patterns
                        if "preferencia" in str(item).lower()
                    ][:10]
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "available": True,
        "enabled": True,
        "last_run": last_run,
        "patterns_count": patterns_count,
        "module_risk_changes": module_risk_changes,
        "preferences_detected": preferences,
        "secrets_persisted_count": 0,
        "status": "idle",
        "summary": summary,
    }


def mission_timeline(handler, job) -> dict:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    events = [
        {
            "event_type": str(ev.get("event_type", "")),
            "reason": redact_sensitive_text(str(ev.get("reason", "")), 400),
            "metadata": _safe_artifacts(ev.get("metadata") if isinstance(ev.get("metadata"), dict) else {}),
        }
        for ev in list(job.execution_trace)[-100:]
    ]
    return {
        "job_id": job.job_id,
        "status": job.status,
        "events": events,
        "conflicts": [_safe_conflict_payload(item) for item in handler.runtime.list_conflicts(job_id=job.job_id)],
        "ask_user_history": artifacts.get("ask_user_history", []),
        "validation_level": _safe_artifacts({"v": artifacts.get("validation_level", {})}).get("v", {}),
    }


def serve_mission_report(handler, job, query: str) -> None:
    params = parse_qs(query)
    fmt = (params.get("format") or ["json"])[0].lower()
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    report_dir = artifacts.get("mission_report_dir")
    if not report_dir and artifacts.get("mission_report_path"):
        report_dir = str(Path(str(artifacts.get("mission_report_path"))).parent)
    if not report_dir:
        handler._json(404, {"error": "report not found"})
        return
    reports_root = (handler.runtime.job_store.jobs_dir.parent / "reports").resolve()
    base = Path(str(report_dir)).resolve()
    try:
        base.relative_to(reports_root)
    except ValueError:
        handler._json(404, {"error": "report outside allowed directory"})
        return
    filename = "report.json" if fmt == "json" else "report.md"
    target = (base / filename).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        handler._json(404, {"error": "not found"})
        return
    if not target.is_file():
        handler._json(404, {"error": "report not found"})
        return
    content = redact_sensitive_text(target.read_text(encoding="utf-8", errors="replace"))
    if fmt == "json":
        handler._text(200, content, content_type="application/json; charset=utf-8")
    else:
        handler._text(200, content, content_type="text/markdown; charset=utf-8")
