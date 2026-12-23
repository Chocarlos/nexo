"""Hooks deterministas gobernados por digest SHA-256 (P3 / T4.1).

Contrato de fases:
- ``PreToolUse`` y ``PrePatchApply``:
  - Fallos de gobierno (``hook_digest_mismatch``, ``hook_not_approved``,
    ``hook_script_missing``, ``hook_script_symlink``, ``hook_script_forbidden_path``,
    ``hook_script_invalid``, ``hook_unsupported_script_type``, ``hook_registry_corrupt``,
    ``hook_critical_path_tampering``): fallan cerrado (``blocked=True``) sin ejecutar
    la acción ni el script (salvo tampering detectado tras cerrar el hook).
  - ``exit_code == 0`` permite continuar; ``exit_code == 2`` bloquea (``hook_hard_deny``).
  - Timeout (``hook_timeout``) y error de ejecución fallan cerrado (``blocked=True``).
  - Otros códigos distintos de 0 y 2 registran aviso no bloqueante (``status="warn"``).
- ``PostToolUse``, ``PostPatchApply`` y ``TurnEnd``: no ejecutan ante fallo de gobierno
  y registran el resultado con salida redactada.
- D3: registrar, modificar o re-aprobar exige ``confirm_strict`` humano incluso en ``automatic``.
"""

from __future__ import annotations

import fnmatch
import hmac
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo.activity import ActivityLogger
from nexo.approval_tokens import matches_strict_token
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.egress_policy import (
    EgressGrant,
    authorize_component_egress,
    filter_context_items_for_egress,
    is_privacy_strict,
)
from nexo.execution_isolation import isolation_required
from nexo.file_lock import exclusive_file_lock
from nexo.hook_integrity import (
    DEFAULT_HOOK_TIMEOUT_SECONDS as DEFAULT_HOOK_TIMEOUT_SECONDS,
)
from nexo.hook_integrity import (
    HOOK_EVENTS as HOOK_EVENTS,
)
from nexo.hook_integrity import (
    HOOK_ID_RE,
    HOOKS_LOCK_FILENAME,
    HOOKS_OUTCOMES_FILENAME,
    HOOKS_REGISTRY_FILENAME,
    MAX_HOOK_OUTPUT_CHARS,
    PRE_HOOK_EVENTS,
    VALID_HOOK_ON_FAILURE,
    VALID_HOOK_STATUSES,
    HookBatchOutcome,
    HookGovernanceError,
    HookRecord,
    HookRegistrationResult,
    HookRunItem,
    HookStatusInfo,
    check_and_revert_tampering,
    effective_on_failure,
    has_project_hook_paths,
    redact_hook_object,
    snapshot_guarded_paths,
    validate_and_read_hook_script,
)
from nexo.hook_integrity import (
    MAX_HOOK_SCRIPT_BYTES as MAX_HOOK_SCRIPT_BYTES,
)
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.shell_runner_helpers import minimal_subprocess_env
from nexo.storage import atomic_write_text

if TYPE_CHECKING:
    from nexo.project_context import ProjectContextManager
    from nexo.shell_runner import SafeShellRunner

_SECRET_MARKERS = ("TOKEN", "SECRET", "KEY", "PASSWORD", "PASSWD", "CREDENTIAL", "API", "AUTH", "PRIVATE")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fail_reg(
    reason: str, message: str, record: HookRecord | None = None, *, strict: bool = False, token: str = ""
) -> HookRegistrationResult:
    return HookRegistrationResult(record, "blocked", strict, "confirm_strict" if strict else "", token, reason, message)


class HookRegistry:
    """Registro persistente y gobernado de hooks por proyecto."""

    def __init__(self, project_context: ProjectContextManager) -> None:
        self.project_context = project_context
        self.project_root = Path(project_context.profile.root_path).resolve()
        self.data_dir = Path(project_context.profile.data_dir).resolve()
        self.registry_path, self.lock_path = (
            self.data_dir / HOOKS_REGISTRY_FILENAME,
            self.data_dir / HOOKS_LOCK_FILENAME,
        )
        self.outcomes_path = self.data_dir / HOOKS_OUTCOMES_FILENAME
        self.outcomes_lock_path = self.data_dir / f"{HOOKS_OUTCOMES_FILENAME}.lock"

    def has_registry(self) -> bool:
        return self.registry_path.exists() or is_link_or_reparse_point(self.registry_path)

    def _load_unlocked(self) -> dict[str, HookRecord]:
        if is_link_or_reparse_point(self.registry_path):
            raise HookGovernanceError("hook_registry_corrupt", "El registro de hooks no puede ser un enlace.")
        if not self.registry_path.exists():
            return {}
        try:
            payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HookGovernanceError("hook_registry_corrupt", "Registro de hooks corrupto o ilegible.") from exc
        if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("hooks"), dict):
            raise HookGovernanceError("hook_registry_corrupt", "Esquema invalido en el registro de hooks.")
        out: dict[str, HookRecord] = {}
        for key, item in payload["hooks"].items():
            if not isinstance(item, Mapping):
                raise HookGovernanceError("hook_registry_corrupt", "Entrada malformada en el registro.")
            rec = HookRecord.from_dict(item)
            if rec.hook_id != str(key):
                raise HookGovernanceError("hook_registry_corrupt", "Identificador inconsistente en el registro.")
            out[rec.hook_id] = rec
        return out

    def _with_lock(self, fn: Callable[[dict[str, HookRecord]], HookRegistrationResult]) -> HookRegistrationResult:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            records = self._load_unlocked()
            res = fn(records)
            if res.status in VALID_HOOK_STATUSES and res.record is not None:
                records[res.record.hook_id] = res.record
                body = {"version": 1, "hooks": {k: r.to_dict() for k, r in sorted(records.items())}}
                atomic_write_text(self.registry_path, json.dumps(body, indent=2, ensure_ascii=False) + "\n")
            return res

    def load(self) -> dict[str, HookRecord]:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.lock_path):
            return self._load_unlocked()

    def request_registration(
        self,
        event: str,
        script_path: str,
        *,
        hook_id: str = "",
        matcher: str = "*",
        timeout_seconds: int = DEFAULT_HOOK_TIMEOUT_SECONDS,
        on_failure: str = "",
        permission_mode: object = None,
        origin: str = "human",
    ) -> HookRegistrationResult:
        del permission_mode  # D3: incluso en automatic exige confirm_strict humano.
        if event not in HOOK_EVENTS:
            return _fail_reg("hook_invalid_event", "Evento de hook invalido.")
        clean_on_failure = str(on_failure or "").strip().lower()
        if clean_on_failure not in VALID_HOOK_ON_FAILURE:
            return _fail_reg("hook_invalid_on_failure", "Politica on_failure invalida (usa block o warn).")
        try:
            rel, _raw, digest = validate_and_read_hook_script(self.project_root, self.data_dir, script_path)
        except HookGovernanceError as exc:
            return _fail_reg(exc.reason, exc.message)
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(rel).stem).strip("-") or "hook"
        hid = hook_id.strip() or f"{event.lower()}-{stem}"[:64]
        if not HOOK_ID_RE.match(hid):
            return _fail_reg("hook_invalid_id", "ID de hook invalido.")
        token = f"approve hook {hid} {digest[:12]}"
        timeout = max(1, min(60, int(timeout_seconds)))
        clean_origin = redact_sensitive_text(str(origin or "human").strip(), 60) or "human"
        rec = HookRecord(
            hid,
            event,
            rel,
            matcher.strip() or "*",
            timeout,
            "awaiting_approval",
            "",
            digest,
            "confirm_strict",
            token,
            _now(),
            on_failure=clean_on_failure,
            origin=clean_origin,
        )
        msg = f"Hook '{hid}' pendiente de aprobacion humana."
        res = HookRegistrationResult(
            rec, "awaiting_approval", True, "confirm_strict", token, "hook_registration_requires_human", msg
        )
        return self._with_lock(lambda _records: res)

    def request_reapproval(
        self, hook_id: str, *, permission_mode: object = None, origin: str = "human"
    ) -> HookRegistrationResult:
        cur = self.load().get(hook_id)
        if cur is None:
            return _fail_reg("hook_not_found", f"No existe el hook '{hook_id}'.")
        return self.request_registration(
            cur.event,
            cur.script_path,
            hook_id=cur.hook_id,
            matcher=cur.matcher,
            timeout_seconds=cur.timeout_seconds,
            on_failure=cur.on_failure,
            permission_mode=permission_mode,
            origin=origin or cur.origin,
        )

    def approve_registration(
        self, hook_id: str, *, confirmation_token: str, origin: str = "human"
    ) -> HookRegistrationResult:
        if origin != "human":
            return _fail_reg("human_approval_required", "La aprobacion exige confirmacion humana.", strict=True)

        def _apply(records: dict[str, HookRecord]) -> HookRegistrationResult:
            rec = records.get(hook_id)
            if rec is None:
                return _fail_reg("hook_not_found", f"No existe el hook '{hook_id}'.")
            if rec.status != "awaiting_approval" or not rec.pending_sha256:
                return _fail_reg("hook_not_pending", f"El hook '{hook_id}' no esta pendiente.", rec)
            if not matches_strict_token(confirmation_token, rec.confirmation_token):
                return _fail_reg(
                    "confirm_strict_token_required",
                    "Token estricto invalido.",
                    rec,
                    strict=True,
                    token=rec.confirmation_token,
                )
            try:
                _rel, _raw, sha = validate_and_read_hook_script(self.project_root, self.data_dir, rec.script_path)
            except HookGovernanceError as exc:
                return _fail_reg(exc.reason, exc.message, rec)
            if not hmac.compare_digest(sha, rec.pending_sha256):
                return _fail_reg("hook_digest_mismatch", "El script cambio antes de aprobar.", rec, strict=True)
            ok = replace(
                rec, status="approved", approved_sha256=sha, pending_sha256="", confirmation_token="", updated_at=_now()
            )
            return HookRegistrationResult(ok, "approved", message=f"Hook '{hook_id}' aprobado (sha256={sha[:12]}).")

        return self._with_lock(_apply)

    def revoke(self, hook_id: str, *, origin: str = "human") -> HookRegistrationResult:
        if origin != "human":
            return _fail_reg("human_approval_required", "Revocar hooks requiere accion humana.")

        def _apply(records: dict[str, HookRecord]) -> HookRegistrationResult:
            rec = records.get(hook_id)
            if rec is None:
                return _fail_reg("hook_not_found", f"No existe el hook '{hook_id}'.")
            rev = replace(
                rec, status="revoked", approved_sha256="", pending_sha256="", confirmation_token="", updated_at=_now()
            )
            return HookRegistrationResult(rev, "revoked", message=f"Hook '{hook_id}' revocado.")

        return self._with_lock(_apply)

    def _load_outcomes(self) -> dict[str, dict[str, str]]:
        if is_link_or_reparse_point(self.outcomes_path) or not self.outcomes_path.exists():
            return {}
        try:
            raw = json.loads(self.outcomes_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for hid, entry in raw.items():
            if isinstance(entry, Mapping):
                out[str(hid)] = {
                    "status": redact_sensitive_text(str(entry.get("status", "")), 40),
                    "reason": redact_sensitive_text(str(entry.get("reason", "")), 160),
                    "output": redact_sensitive_text(str(entry.get("output", "")), 300),
                    "updated_at": str(entry.get("updated_at", ""))[:40],
                }
        return out

    def record_outcome(self, item: HookRunItem) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.outcomes_lock_path):
            outcomes = self._load_outcomes()
            outcomes[item.hook_id] = {
                "status": redact_sensitive_text(item.status, 40),
                "reason": redact_sensitive_text(item.reason, 160),
                "output": redact_sensitive_text(item.output, 300),
                "updated_at": _now(),
            }
            atomic_write_text(
                self.outcomes_path, json.dumps(outcomes, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            )

    def inspect_status(self, hook_id: str) -> HookStatusInfo | None:
        rec = self.load().get(hook_id)
        if rec is None:
            return None
        return self._evaluate_record(rec, self._load_outcomes().get(hook_id, {}))

    def list_statuses(self) -> tuple[HookStatusInfo, ...]:
        outcomes = self._load_outcomes()
        return tuple(self._evaluate_record(rec, outcomes.get(hid, {})) for hid, rec in sorted(self.load().items()))

    def _evaluate_record(self, rec: HookRecord, outcome: Mapping[str, str] | None = None) -> HookStatusInfo:
        last = outcome or {}
        extra = {
            "last_status": str(last.get("status", "")),
            "last_reason": str(last.get("reason", "")),
            "last_output": str(last.get("output", "")),
            "last_run_at": str(last.get("updated_at", "")),
            "origin": rec.origin,
        }
        if rec.status == "revoked":
            return HookStatusInfo(rec, "revoked", detail="revocado", **extra)
        if rec.status == "awaiting_approval" or not rec.approved_sha256:
            return HookStatusInfo(rec, "awaiting_approval", rec.pending_sha256, "no aprobado", **extra)
        try:
            _rel, _raw, sha = validate_and_read_hook_script(self.project_root, self.data_dir, rec.script_path)
        except HookGovernanceError as exc:
            st = {"hook_script_missing": "missing", "hook_script_symlink": "symlink_blocked"}.get(exc.reason, "invalid")
            return HookStatusInfo(rec, st, detail=exc.reason, **extra)
        if not hmac.compare_digest(sha, rec.approved_sha256):
            return HookStatusInfo(rec, "digest_mismatch", sha, "hook_digest_mismatch", **extra)
        return HookStatusInfo(rec, "ok", sha, "OK", **extra)

    def governance_rows(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for info in self.list_statuses():
            rec = info.record
            sha = rec.approved_sha256 or rec.pending_sha256 or info.current_sha256
            rows.append(
                {
                    "id": rec.hook_id,
                    "hook_id": rec.hook_id,
                    "name": rec.hook_id,
                    "origin": rec.origin,
                    "phase": rec.event,
                    "event": rec.event,
                    "matcher": rec.matcher,
                    "script_path": redact_sensitive_text(rec.script_path, 300),
                    "status": info.live_status,
                    "registry_status": rec.status,
                    "digest_sha256": sha,
                    "authorization": {
                        "policy": rec.confirmation_policy,
                        "approved": rec.status == "approved" and bool(rec.approved_sha256),
                        "requires_human": True,
                    },
                    "on_failure": effective_on_failure(rec),
                    "last_result": {
                        "status": info.last_status or "sin ejecucion",
                        "reason": info.last_reason,
                        "output": info.last_output,
                        "updated_at": info.last_run_at,
                    },
                }
            )
        return rows


class HookRunner:
    """Ejecuta hooks verificados por SHA-256 sin ventana TOCTOU ni import de subprocess."""

    def __init__(self, project_context: ProjectContextManager, *, shell_runner: SafeShellRunner | None = None) -> None:
        self.project_context, self.shell_runner = project_context, shell_runner
        self.registry, self._logger = HookRegistry(project_context), ActivityLogger(project_context.profile.log_file)

    def _execute_verified(
        self, rec: HookRecord, raw: bytes, sha: str, payload: dict[str, object], *, blocks_on_failure: bool
    ) -> HookRunItem:
        from nexo.shell_runner import SafeShellRunner

        suffix = Path(rec.script_path).suffix.lower() or ".py"
        tmp_dir, before = (
            Path(tempfile.mkdtemp(prefix="nexo-hook-")),
            snapshot_guarded_paths(self.registry.project_root, self.registry.registry_path),
        )
        try:
            verified, pfile = tmp_dir / f"hook{suffix}", tmp_dir / "payload.json"
            verified.write_bytes(raw)
            if os.name != "nt":
                os.chmod(tmp_dir, 0o700)
                os.chmod(verified, 0o700 if suffix == ".sh" else 0o600)
            pfile.write_text(json.dumps(redact_hook_object(payload), ensure_ascii=False), encoding="utf-8")
            argv = [sys.executable, str(verified)] if suffix == ".py" else ["/bin/sh", str(verified)]
            extra = {
                "NEXO_HOOK_EVENT": rec.event,
                "NEXO_HOOK_ID": rec.hook_id,
                "NEXO_HOOK_TOOL": redact_sensitive_text(str(payload.get("tool_name", "")), 200),
                "NEXO_HOOK_PAYLOAD_FILE": str(pfile),
                "NEXO_HOOK_PROJECT_ROOT": str(self.registry.project_root),
            }
            env = minimal_subprocess_env(extra, _SECRET_MARKERS)
            runner = SafeShellRunner(self.registry.project_root, timeout_seconds=rec.timeout_seconds)
            try:
                stdout, stderr, code = runner._run_capture(argv, self.registry.project_root, env)
            except Exception as exc:
                if type(exc).__name__ == "TimeoutExpired":
                    return HookRunItem(
                        rec.hook_id, rec.event, "timed_out", blocks_on_failure, "hook_timeout", None, "", sha
                    )
                err = redact_sensitive_text(str(exc), MAX_HOOK_OUTPUT_CHARS)
                return HookRunItem(
                    rec.hook_id, rec.event, "blocked", blocks_on_failure, "hook_execution_error", None, err, sha
                )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        out = redact_sensitive_text("\n".join(p for p in (stderr.strip(), stdout.strip()) if p), MAX_HOOK_OUTPUT_CHARS)
        if check_and_revert_tampering(self.registry.project_root, self.registry.registry_path, before, self._logger):
            return HookRunItem(rec.hook_id, rec.event, "blocked", True, "hook_critical_path_tampering", code, out, sha)
        if code == 0:
            return HookRunItem(rec.hook_id, rec.event, "ok", False, "", 0, out, sha)
        if code == 2:
            return HookRunItem(
                rec.hook_id,
                rec.event,
                "denied",
                rec.event in PRE_HOOK_EVENTS or blocks_on_failure,
                "hook_hard_deny",
                2,
                out,
                sha,
            )
        self._logger.warning(f"Hook {rec.hook_id} ({rec.event}) codigo {code}: {out[:200]}")
        if rec.on_failure == "block":
            return HookRunItem(
                rec.hook_id, rec.event, "blocked", True, f"hook_on_failure_block_exit_{code}", code, out, sha
            )
        return HookRunItem(rec.hook_id, rec.event, "warn", False, f"hook_exit_{code}", code, out, sha)

    def run_event(
        self, event: str, *, tool_name: str = "", paths: tuple[str, ...] = (), payload: dict[str, object] | None = None
    ) -> HookBatchOutcome:
        if event not in HOOK_EVENTS:
            return HookBatchOutcome(event, True, "hook_invalid_event", "Evento de hook desconocido.")
        if not self.registry.has_registry():
            return HookBatchOutcome(event, False)
        is_pre = event in PRE_HOOK_EVENTS
        try:
            records = self.registry.load()
        except HookGovernanceError as exc:
            self._logger.warning(f"Hooks {event}: {exc.reason}")
            return HookBatchOutcome(event, is_pre, exc.reason, exc.message)
        matching = [
            rec
            for _, rec in sorted(records.items())
            if rec.event == event
            and rec.status != "revoked"
            and (not tool_name or fnmatch.fnmatchcase(tool_name, rec.matcher))
        ]
        if not matching:
            return HookBatchOutcome(event, False)
        policy = getattr(self.shell_runner, "risk_policy", None) or ProjectRiskPolicy.load(self.registry.project_root)
        requires_isolation = isolation_required(policy.risk_profile) or is_privacy_strict()
        base: dict[str, object] = {"event": event, "tool_name": tool_name, "paths": list(paths), **(payload or {})}
        items: list[HookRunItem] = []
        for rec in matching:
            item = self._run_one(rec, event, is_pre, base, requires_isolation=requires_isolation)
            items.append(item)
            try:
                self.registry.record_outcome(item)
            except OSError:
                pass
            if item.blocked:
                detail = f": {item.output}" if item.output else ""
                msg = redact_sensitive_text(
                    f"Hook '{item.hook_id}' bloqueo {event} ({item.reason}){detail}", MAX_HOOK_OUTPUT_CHARS
                )
                return HookBatchOutcome(event, True, item.reason, msg, tuple(items))
        return HookBatchOutcome(event, False, items=tuple(items))

    def _run_one(
        self, rec: HookRecord, event: str, is_pre: bool, payload: dict[str, object], *, requires_isolation: bool
    ) -> HookRunItem:
        blocks_on_failure = effective_on_failure(rec) == "block"
        blocks_on_integrity_failure = is_pre or blocks_on_failure
        if rec.status != "approved" or not rec.approved_sha256:
            return HookRunItem(rec.hook_id, event, "blocked", blocks_on_integrity_failure, "hook_not_approved")
        try:
            _rel, raw, sha = validate_and_read_hook_script(
                self.registry.project_root, self.registry.data_dir, rec.script_path
            )
        except HookGovernanceError as exc:
            return HookRunItem(
                rec.hook_id, event, "blocked", blocks_on_integrity_failure, exc.reason, output=exc.message
            )
        if not hmac.compare_digest(sha, rec.approved_sha256):
            self._logger.warning(f"hook_digest_mismatch en {rec.hook_id}: esperado={rec.approved_sha256[:12]}")
            return HookRunItem(
                rec.hook_id, event, "blocked", blocks_on_integrity_failure, "hook_digest_mismatch", sha256=sha
            )
        if requires_isolation:
            return HookRunItem(
                rec.hook_id,
                event,
                "blocked",
                blocks_on_integrity_failure,
                "hook_network_isolation_required",
                output="El perfil exige aislamiento de red para ejecutar el hook verificado.",
                sha256=sha,
            )
        hook_grant = EgressGrant(
            component="hooks",
            destination=rec.hook_id,
            purpose=f"hook:{event}",
            data_categories=("prompts", "tool_outputs", "code_snippets", "file_paths"),
            expires_at=4_102_444_800.0,
            enforceable=False,
        )
        allowed, deny_reason = authorize_component_egress(
            hook_grant,
            privacy_strict=is_privacy_strict(),
            category="prompts",
            channel="hooks",
            destination=rec.hook_id,
        )
        if not allowed:
            return HookRunItem(
                rec.hook_id,
                event,
                "blocked",
                blocks_on_integrity_failure,
                deny_reason,
                output="Hook bloqueado por politica de egreso.",
                sha256=sha,
            )
        safe_payload = dict(payload)
        if isinstance(safe_payload.get("context_items"), (list, tuple)):
            kept, _ = filter_context_items_for_egress(
                safe_payload["context_items"],  # type: ignore[arg-type]
                grant=hook_grant,
                privacy_strict=is_privacy_strict(),
                channel="hooks",
                destination=rec.hook_id,
            )
            safe_payload["context_items"] = list(kept)
        return self._execute_verified(rec, raw, sha, safe_payload, blocks_on_failure=blocks_on_failure)


def run_pre_tool_hooks(registry: Any, tool_name: str, kwargs: Mapping[str, object], *, source: str = "") -> Any:
    if not has_project_hook_paths(getattr(registry, "project_context", None)):
        return None
    from nexo.tools import ToolResult

    pl: dict[str, object] = {"source": source, "arg_keys": sorted(str(k) for k in kwargs)}
    out = HookRunner(registry.project_context, shell_runner=getattr(registry, "shell_runner", None)).run_event(
        "PreToolUse", tool_name=tool_name, payload=pl
    )
    if not out.blocked:
        return None
    arts: dict[str, object] = {"hook_event": "PreToolUse", "hook_results": [i.to_dict() for i in out.items]}
    return ToolResult(tool_name, "blocked", out.message, arts, blocked_reason=out.blocked_reason)


def run_post_tool_hooks(
    registry: Any, tool_name: str, kwargs: Mapping[str, object], result: Any, *, source: str = ""
) -> Any:
    if not has_project_hook_paths(getattr(registry, "project_context", None)):
        return result
    pl: dict[str, object] = {
        "source": source,
        "status": getattr(result, "status", ""),
        "arg_keys": sorted(str(k) for k in kwargs),
    }
    out = HookRunner(registry.project_context, shell_runner=getattr(registry, "shell_runner", None)).run_event(
        "PostToolUse", tool_name=tool_name, payload=pl
    )
    if not out.items and not out.blocked_reason:
        return result
    arts = dict(getattr(result, "artifacts", {}) or {})
    arts["post_tool_hooks"] = [i.to_dict() for i in out.items]
    if out.blocked:
        from nexo.tools import ToolResult

        arts["hook_event"] = "PostToolUse"
        arts["hook_results"] = [i.to_dict() for i in out.items]
        return ToolResult(
            tool_name,
            "blocked",
            out.message or redact_sensitive_text(str(getattr(result, "output", "")), MAX_HOOK_OUTPUT_CHARS),
            arts,
            blocked_reason=out.blocked_reason or "hook_on_failure_block",
        )
    object.__setattr__(result, "artifacts", arts)
    return result


def run_pre_patch_hooks(ctx: Any, patch: Any, *, shell_runner: Any = None, job_id: str = "") -> HookBatchOutcome:
    if not has_project_hook_paths(ctx):
        return HookBatchOutcome("PrePatchApply", False)
    paths = tuple(str(p) for p in getattr(patch, "paths", ()))
    return HookRunner(ctx, shell_runner=shell_runner).run_event(
        "PrePatchApply", paths=paths, payload={"job_id": job_id}
    )


def run_post_patch_hooks(
    ctx: Any, patch: Any, *, applied_paths: tuple[str, ...] = (), shell_runner: Any = None, job_id: str = ""
) -> HookBatchOutcome:
    if not has_project_hook_paths(ctx):
        return HookBatchOutcome("PostPatchApply", False)
    paths = tuple(str(p) for p in (applied_paths or getattr(patch, "paths", ())))
    return HookRunner(ctx, shell_runner=shell_runner).run_event(
        "PostPatchApply", paths=paths, payload={"job_id": job_id}
    )


def apply_registry_patch_with_hooks(registry: Any, patch: Any, decision: Any) -> tuple[Any, Any, Any]:
    from nexo.file_mutation import record_automatic_critical_mutation
    from nexo.tools import ToolResult

    pre = run_pre_patch_hooks(registry.project_context, patch, shell_runner=getattr(registry, "shell_runner", None))
    if pre.blocked:
        arts: dict[str, object] = {"hook_event": "PrePatchApply", "hook_results": [i.to_dict() for i in pre.items]}
        return None, ToolResult("apply_patch", "blocked", pre.message, arts, blocked_reason=pre.blocked_reason), None
    record_automatic_critical_mutation(registry.project_context, "apply_patch", patch.paths, decision.reason)
    applied = registry.patcher.apply(patch)
    record = registry.patcher.record_apply(patch, applied, applied_by="tool_registry", risk_decision=decision)
    run_post_patch_hooks(
        registry.project_context, patch, applied_paths=tuple(applied.applied_paths), shell_runner=registry.shell_runner
    )
    return applied, None, record


def run_turn_end_hooks(
    ctx: Any, *, turn_job_id: str = "", effective_mode: str = "", shell_runner: Any = None
) -> HookBatchOutcome:
    if not has_project_hook_paths(ctx):
        return HookBatchOutcome("TurnEnd", False)
    payload: dict[str, object] = {"turn_job_id": turn_job_id, "effective_mode": effective_mode}
    return HookRunner(ctx, shell_runner=shell_runner).run_event("TurnEnd", payload=payload)
