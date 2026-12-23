"""Contratos, validación de integridad y defensa anti-tampering para hooks SHA-256 (P3 / T4.1)."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from nexo.activity import ActivityLogger
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.permission_policy import is_critical_mutation_path, is_hook_governance_path
from nexo.redaction import redact_sensitive_text
from nexo.storage import atomic_write_text

HOOK_EVENTS: tuple[str, ...] = ("PreToolUse", "PostToolUse", "PrePatchApply", "PostPatchApply", "TurnEnd")
PRE_HOOK_EVENTS: frozenset[str] = frozenset({"PreToolUse", "PrePatchApply"})
HOOKS_REGISTRY_FILENAME = "hooks_registry.json"
HOOKS_OUTCOMES_FILENAME = "hooks_outcomes.json"
HOOKS_LOCK_FILENAME = "hooks_registry.lock"
MAX_HOOK_SCRIPT_BYTES = 1_048_576
DEFAULT_HOOK_TIMEOUT_SECONDS = 15
MAX_HOOK_OUTPUT_CHARS = 2000
HOOK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
VALID_HOOK_STATUSES = frozenset({"awaiting_approval", "approved", "revoked"})
VALID_HOOK_ON_FAILURE = frozenset({"", "block", "warn"})
_FORBIDDEN_DIRS = frozenset({".git", ".nexo", ".chatbot_data"})


class HookGovernanceError(RuntimeError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class HookRecord:
    hook_id: str
    event: str
    script_path: str
    matcher: str = "*"
    timeout_seconds: int = DEFAULT_HOOK_TIMEOUT_SECONDS
    status: str = "awaiting_approval"
    approved_sha256: str = ""
    pending_sha256: str = ""
    confirmation_policy: str = "confirm_strict"
    confirmation_token: str = ""
    updated_at: str = ""
    on_failure: str = ""
    origin: str = "human"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> HookRecord:
        event = str(raw.get("event", "")).strip()
        hook_id = str(raw.get("hook_id", "")).strip()
        script_path = str(raw.get("script_path", "")).strip()
        status = str(raw.get("status", "")).strip()
        timeout = raw.get("timeout_seconds", DEFAULT_HOOK_TIMEOUT_SECONDS)
        on_failure = str(raw.get("on_failure", "") or "").strip().lower()
        origin = str(raw.get("origin", "human") or "human").strip() or "human"
        if (
            event not in HOOK_EVENTS
            or not HOOK_ID_RE.match(hook_id)
            or not script_path
            or status not in VALID_HOOK_STATUSES
            or type(timeout) is not int
            or on_failure not in VALID_HOOK_ON_FAILURE
        ):
            raise HookGovernanceError("hook_registry_corrupt", "Entrada invalida en el registro de hooks.")
        return cls(
            hook_id=hook_id,
            event=event,
            script_path=script_path,
            matcher=str(raw.get("matcher", "*") or "*").strip() or "*",
            timeout_seconds=max(1, min(60, timeout)),
            status=status,
            approved_sha256=str(raw.get("approved_sha256", "") or "").strip().lower(),
            pending_sha256=str(raw.get("pending_sha256", "") or "").strip().lower(),
            confirmation_policy=str(raw.get("confirmation_policy", "") or "").strip(),
            confirmation_token=str(raw.get("confirmation_token", "") or "").strip(),
            updated_at=str(raw.get("updated_at", "") or ""),
            on_failure=on_failure,
            origin=origin,
        )


def effective_on_failure(rec: HookRecord) -> str:
    if rec.on_failure in {"block", "warn"}:
        return rec.on_failure
    return "block" if rec.event in PRE_HOOK_EVENTS else "warn"


@dataclass(frozen=True)
class HookStatusInfo:
    record: HookRecord
    live_status: str
    current_sha256: str = ""
    detail: str = ""
    last_status: str = ""
    last_reason: str = ""
    last_output: str = ""
    last_run_at: str = ""
    origin: str = "human"


@dataclass(frozen=True)
class HookRegistrationResult:
    record: HookRecord | None
    status: str
    requires_approval: bool = False
    confirmation_policy: str = ""
    confirmation_token: str = ""
    reason: str = ""
    message: str = ""


@dataclass(frozen=True)
class HookRunItem:
    hook_id: str
    event: str
    status: str
    blocked: bool
    reason: str = ""
    exit_code: int | None = None
    output: str = ""
    sha256: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class HookBatchOutcome:
    event: str
    blocked: bool
    blocked_reason: str = ""
    message: str = ""
    items: tuple[HookRunItem, ...] = ()


def has_project_hook_paths(ctx: object) -> bool:
    profile = getattr(ctx, "profile", None)
    return isinstance(getattr(profile, "root_path", None), (str, os.PathLike)) and isinstance(
        getattr(profile, "data_dir", None), (str, os.PathLike)
    )


def redact_hook_object(value: object) -> object:
    if isinstance(value, str):
        return redact_sensitive_text(value, MAX_HOOK_OUTPUT_CHARS)
    if isinstance(value, Mapping):
        return {str(key): redact_hook_object(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_hook_object(item) for item in value]
    return value


def validate_and_read_hook_script(project_root: Path, data_dir: Path, raw_path: str) -> tuple[str, bytes, str]:
    """Valida ruta sin symlinks/junctions y lee el script UNA sola vez para evitar TOCTOU."""
    cleaned = str(raw_path or "").strip().strip('"').strip("'")
    if not cleaned or "\x00" in cleaned:
        raise HookGovernanceError("hook_script_invalid", "Ruta de script de hook invalida.")
    root = project_root.resolve()
    candidate = Path(cleaned)
    lexical = candidate if candidate.is_absolute() else (root / candidate)
    if not lexical.is_relative_to(root):
        resolved_try = lexical.resolve(strict=False)
        if not resolved_try.is_relative_to(root):
            raise HookGovernanceError("hook_script_forbidden_path", "El hook debe vivir dentro del proyecto.")
        lexical = root / resolved_try.relative_to(root)
    rel = lexical.relative_to(root)
    if not rel.parts or ".." in rel.parts:
        raise HookGovernanceError("hook_script_forbidden_path", "Ruta de hook fuera del proyecto.")
    rel_posix = rel.as_posix()
    resolved = lexical.resolve(strict=False)
    forbidden = (
        is_critical_mutation_path(rel_posix)
        or is_hook_governance_path(rel_posix)
        or rel.parts[0].casefold() in _FORBIDDEN_DIRS
        or resolved.is_relative_to(data_dir.resolve())
    )
    if forbidden:
        raise HookGovernanceError("hook_script_forbidden_path", "Ruta prohibida para script de hook.")
    current = root
    for part in rel.parts:
        current = current / part
        if is_link_or_reparse_point(current):
            raise HookGovernanceError("hook_script_symlink", "Los enlaces simbolicos o junctions no estan permitidos.")
    if not resolved.is_relative_to(root):
        raise HookGovernanceError("hook_script_symlink", "La ruta resuelta del hook escapa del proyecto.")
    suffix = lexical.suffix.lower()
    if suffix not in ({".py"} if os.name == "nt" else {".py", ".sh"}):
        raise HookGovernanceError("hook_unsupported_script_type", f"Tipo de script no soportado: {suffix or 'sin ext'}")
    # El descriptor debe abrirse sin esperar un escritor antes de comprobar S_ISREG.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(lexical, flags)
    except FileNotFoundError as exc:
        raise HookGovernanceError("hook_script_missing", "El script del hook no existe en disco.") from exc
    except OSError as exc:
        reason = "hook_script_symlink" if exc.errno == getattr(os, "ELOOP", 40) else "hook_script_invalid"
        raise HookGovernanceError(reason, f"No se pudo abrir el script del hook: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise HookGovernanceError("hook_script_invalid", "El script del hook debe ser un archivo regular.")
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = -1
            data = handle.read(MAX_HOOK_SCRIPT_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > MAX_HOOK_SCRIPT_BYTES:
        raise HookGovernanceError("hook_script_invalid", "El script supera el tamano maximo permitido.")
    return rel_posix, data, hashlib.sha256(data).hexdigest()


def snapshot_guarded_paths(project_root: Path, registry_path: Path) -> tuple[dict[str, bytes], bytes | None]:
    hooks_dir = project_root / ".git" / "hooks"
    git_hooks: dict[str, bytes] = {}
    if hooks_dir.is_dir() and not is_link_or_reparse_point(hooks_dir):
        for item in sorted(hooks_dir.rglob("*")):
            if item.is_file() and not is_link_or_reparse_point(item):
                git_hooks[item.relative_to(hooks_dir).as_posix()] = item.read_bytes()
    reg_bytes = registry_path.read_bytes() if registry_path.is_file() else None
    return git_hooks, reg_bytes


def check_and_revert_tampering(
    project_root: Path,
    registry_path: Path,
    before: tuple[dict[str, bytes], bytes | None],
    logger: ActivityLogger,
) -> bool:
    before_git, before_reg = before
    hooks_dir = project_root / ".git" / "hooks"
    tampered = is_link_or_reparse_point(hooks_dir)
    if not tampered and hooks_dir.is_dir():
        for item in sorted(hooks_dir.rglob("*")):
            if not (item.is_file() or is_link_or_reparse_point(item)):
                continue
            rel = item.relative_to(hooks_dir).as_posix()
            if rel not in before_git:
                tampered = True
                item.unlink(missing_ok=True)
            elif not is_link_or_reparse_point(item) and item.read_bytes() != before_git[rel]:
                tampered = True
                item.write_bytes(before_git[rel])
        for rel, data in before_git.items():
            target = hooks_dir / rel
            if not target.exists():
                tampered = True
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    current_reg = registry_path.read_bytes() if registry_path.is_file() else None
    if before_reg is not None and current_reg != before_reg:
        tampered = True
        atomic_write_text(registry_path, before_reg.decode("utf-8", errors="replace"))
    if tampered:
        logger.warning("hook_critical_path_tampering: mutacion no autorizada en .git/hooks o registro revertida")
    return tampered
