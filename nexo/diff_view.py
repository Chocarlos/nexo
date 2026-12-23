"""Safe diff view-model + checkpoint explorer for the composer (GAP-NEXO-004).

Turns a job's structured patch (`artifacts["proposed_patch"]` /
`job.pending_patch`) into a redacted, reviewable view-model with per-file hunks,
additions/deletions, pre/post content hashes and a risk class — so a user can
review changes before approving. Also exposes semantic checkpoints (redacted).

Restore is intentionally NOT mutating here: `SemanticCheckpoint.state_hash` is a
non-reversible fingerprint and no per-checkpoint snapshot is persisted, so real
restore is reported as unsupported (honest) rather than faked.
"""

from __future__ import annotations

import hashlib
from difflib import unified_diff
from typing import TYPE_CHECKING

from nexo.job_memory import memory_from_job
from nexo.redaction import redact_before_persist, redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy

if TYPE_CHECKING:  # pragma: no cover - typing only
    from nexo.jobs import AgentJob
    from nexo.project_context import ProjectContextManager

_MAX_HUNK_CHARS = 12_000
_OP_RISK = {
    "create": "FILE_CREATE",
    "delete": "FILE_DELETE",
    "rename": "FILE_WRITE",
    "replace": "FILE_WRITE",
}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _read_before(project_context: ProjectContextManager | None, path: str) -> str:
    if project_context is None:
        return ""
    try:
        target = project_context.resolve_path(path)
    except (ValueError, OSError):
        return ""
    if not target.is_file():
        return ""
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - defensive
        return ""


def build_diff_view(job: AgentJob, *, project_context: ProjectContextManager | None = None) -> dict:
    """Build a redacted, structured diff view-model for a job's pending patch."""
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    proposed = artifacts.get("proposed_patch") or job.pending_patch or {}
    if not isinstance(proposed, dict):
        proposed = {}
    raw = proposed.get("changes")
    raw_changes: list = raw if isinstance(raw, list) else []
    proposed_risk = str(proposed.get("risk_class", "") or "")

    files: list[dict] = []
    total_add = 0
    total_del = 0
    for change in raw_changes:
        if not isinstance(change, dict):
            continue
        path = str(change.get("path", "")).strip()
        if not path:
            continue
        operation = str(change.get("operation", "replace")).lower()
        new_content = str(change.get("content", ""))
        new_path = str(change.get("new_path", "") or path)
        before_text = _read_before(project_context, path) if operation != "create" else ""
        before_lines = before_text.splitlines()
        after_lines = new_content.splitlines() if operation != "delete" else []
        diff_lines = list(
            unified_diff(before_lines, after_lines, fromfile=f"a/{path}", tofile=f"b/{new_path}", lineterm="")
        )
        additions = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
        deletions = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
        total_add += additions
        total_del += deletions
        sensitive = ProjectRiskPolicy.is_sensitive_path(path)
        files.append(
            {
                "path": path,
                "operation": operation,
                "language": str(change.get("language", "text")),
                "additions": additions,
                "deletions": deletions,
                "pre_hash": _sha256(before_text),
                "post_hash": _sha256(new_content),
                "risk_class": proposed_risk or _OP_RISK.get(operation, "FILE_WRITE"),
                "sensitive": sensitive,
                "hunks": redact_sensitive_text("\n".join(diff_lines), _MAX_HUNK_CHARS),
            }
        )

    expected_tests = [str(item) for item in (artifacts.get("expected_tests") or []) if str(item).strip()]
    # Fuente textual cruda `safe_diff.patch` (reporting._safe_diff_patch) hecha
    # VISIBLE y redactada, junto a la reconstruccion estructurada (GAP-NEXO-004).
    raw_safe = artifacts.get("safe_diff_patch") or artifacts.get("diff") or ""
    safe_diff_patch = redact_sensitive_text(str(raw_safe), 20000) if isinstance(raw_safe, str) else ""
    return {
        "job_id": job.job_id,
        "has_changes": bool(files),
        "risk_class": proposed_risk,
        "summary": {"files": len(files), "additions": total_add, "deletions": total_del},
        "expected_tests": expected_tests,
        "diff_source": "proposed_patch" if files else ("safe_diff_patch" if safe_diff_patch else "none"),
        "safe_diff_patch": safe_diff_patch,
        "files": files,
    }


def build_checkpoints_view(job: AgentJob) -> dict:
    """List the job's semantic checkpoints (redacted).

    El state_hash del checkpoint sigue siendo un fingerprint no reversible. El
    restore REAL (GAP-NEXO-004) opera a nivel de PATCH (no de checkpoint): cuando
    `NEXO_PATCH_SNAPSHOTS=1` esta habilitado, cada patch aplicado persiste un
    pre-image byte-exacto y se puede revertir, gated por aprobacion, via el tool
    `restore_patch` (patch_id). Con el flag OFF, solo el preview esta disponible.
    """
    from nexo.patch_snapshot_store import patch_snapshots_enabled

    memory = memory_from_job(job)
    checkpoints = [redact_before_persist(cp.to_dict()) for cp in memory.semantic_checkpoints]
    snapshots_enabled = patch_snapshots_enabled()
    return {
        "job_id": job.job_id,
        "count": len(checkpoints),
        "checkpoints": checkpoints,
        "restore_supported": snapshots_enabled,
        "restore_mechanism": "restore_patch" if snapshots_enabled else "",
        "restore_note": (
            "restore real disponible a nivel de patch via el tool `restore_patch` (gated por "
            "aprobacion, verifica hash, fence). El state_hash del checkpoint no es reversible."
            if snapshots_enabled
            else (
                "preview disponible; restore persistente OFF (habilita NEXO_PATCH_SNAPSHOTS=1). "
                "El state_hash del checkpoint es un fingerprint no reversible (GAP-NEXO-004)."
            )
        ),
    }


def build_checkpoint_preview(job: AgentJob, checkpoint_id: str) -> dict | None:
    """Preview a single checkpoint (no mutation). Returns None if not found."""
    memory = memory_from_job(job)
    for checkpoint in memory.semantic_checkpoints:
        if checkpoint.checkpoint_id == checkpoint_id:
            payload = redact_before_persist(checkpoint.to_dict())
            return {
                "job_id": job.job_id,
                "checkpoint": payload,
                "mutates": False,
                "note": "preview de solo lectura; no aplica ningun cambio al workspace.",
            }
    return None
