"""Git / PR workflow - local-first, gated remote (GAP-NEXO-012).

Local-first and safe by construction:
- ``GitReader`` runs ONLY read-only git (status/branch/diff/log) with fixed args
  and rejects write-looking flags. It never pushes/commits/merges.
- ``generate_pr_description`` / ``review_comment_drafts`` produce drafts that
  are never sent automatically.
- Remote GitHub is opt-in and gated. The real connector can read PR/issues/
  comments/checks into ``ContextItem`` and create a draft PR after explicit
  approval, but it never shells out to git.

Everything user-facing is redacted so a token in a commit/diff/API response
does not leak to audit, logs, docs or UI contracts.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from nexo.context_items import (
    ContextItem,
    ContextKind,
    ContextOrigin,
    ExtractionStatus,
    RedactionStatus,
    TrustLevel,
    approx_tokens,
    new_context_id,
    sha256_hex,
)
from nexo.contracts import JsonDict
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.redaction import count_secrets, redact_payload_tree, redact_sensitive_text
from nexo.risk_policy import RiskClass
from nexo.web_tools import (
    _PINNED_TARGETS,
    _AddrInfo,
    _PinnedHTTPHandler,
    _PinnedHTTPSHandler,
    _resolve_public_addresses,
)

GitRunner = Callable[[Sequence[str]], str]
GitHubRequest = Callable[[str, str, dict[str, str], bytes | None], JsonDict]

# SOLO subcomandos de lectura pura. branch/remote/show/commit/push/merge quedan
# FUERA por forma exacta: `git branch <n>` crea ramas, `git remote add` muta, etc.
# Para la rama actual se usa `rev-parse --abbrev-ref HEAD`, no `branch`.
_READ_ONLY_GIT = frozenset({"status", "diff", "log", "rev-parse"})
# Argumentos que convierten un comando de lectura en escritura (p.ej. diff --output).
_FORBIDDEN_GIT_TOKENS = frozenset({"--output", "-o", "--output-directory", "-O"})
# Endurecimiento de lecturas (informe #25 1.4): la configuracion LOCAL del repo
# inspeccionado puede ejecutar comandos en el host incluso con salida por pipe.
# Vectores verificados empiricamente el 17-10-2026:
#   - `core.fsmonitor=<cmd>` se ejecuta con `git status --porcelain`.
#   - `diff.external=<cmd>` y textconv (`diff.<driver>.command` via .gitattributes)
#     se ejecutan con `git diff` completo.
#   - `core.pager` solo aplica con tty, pero se neutraliza por defensa en
#     profundidad. Los alias de repo NO sombrean builtins (verificado).
_GIT_READ_HARDENING: tuple[str, ...] = (
    "core.pager=cat",
    "core.fsmonitor=false",
    "diff.external=",
)


def _git_read_env() -> dict[str, str]:
    """Entorno saneado para lecturas git: sin GIT_* heredado (GIT_DIR,
    GIT_INDEX_FILE, GIT_CONFIG... pueden redirigir la lectura a rutas ajenas)
    y sin config de sistema, que no pertenece al repo inspeccionado."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_ATTR_NOSYSTEM"] = "1"
    return env


_SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_SAFE_WORKTREE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class GitRemoteError(Exception):
    """Remote git/GitHub action blocked by a precondition."""


class GitApprovalRequired(Exception):
    """A remote action (e.g. create PR) needs explicit approval and none was given."""


@dataclass(frozen=True)
class GitStatus:
    branch: str
    staged: tuple[str, ...] = ()
    unstaged: tuple[str, ...] = ()
    untracked: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not (self.staged or self.unstaged or self.untracked)

    def to_dict(self) -> JsonDict:
        return {
            "branch": self.branch,
            "staged": list(self.staged),
            "unstaged": list(self.unstaged),
            "untracked": list(self.untracked),
            "clean": self.clean,
        }


@dataclass(frozen=True)
class GitWorktree:
    path: str
    head: str = ""
    branch: str = ""
    detached: bool = False
    bare: bool = False
    current: bool = False

    def to_dict(self) -> JsonDict:
        return {
            "path": redact_sensitive_text(self.path, 600),
            "head": redact_sensitive_text(self.head, 120),
            "branch": redact_sensitive_text(self.branch, 240),
            "detached": self.detached,
            "bare": self.bare,
            "current": self.current,
        }


@dataclass(frozen=True)
class GitWorktreePlan:
    action: str
    path: str
    argv: tuple[str, ...]
    branch: str = ""
    name: str = ""
    base_ref: str = "HEAD"
    managed_root: str = ""

    @property
    def command_text(self) -> str:
        return " ".join(self.argv)

    def to_dict(self) -> JsonDict:
        return {
            "action": self.action,
            "path": redact_sensitive_text(self.path, 600),
            "name": self.name,
            "branch": redact_sensitive_text(self.branch, 240),
            "base_ref": redact_sensitive_text(self.base_ref, 120),
            "argv": [redact_sensitive_text(item, 600) for item in self.argv],
            "managed_root": redact_sensitive_text(self.managed_root, 600),
            "requires_confirmation": True,
            "confirmation_policy": "confirm_strict",
            "confirmation_token": "git worktree",
        }


class GitReader:
    """Read-only git access. Default uses subprocess; runner injectable for tests."""

    def __init__(self, project_root, *, runner: GitRunner | None = None) -> None:
        self._root = project_root
        self._runner = runner or self._default_runner

    def _default_runner(self, args: Sequence[str]) -> str:
        if tuple(args) == ("worktree", "list", "--porcelain"):
            pass
        elif not args or args[0] not in _READ_ONLY_GIT:
            raise ValueError(f"git read-only: subcomando no permitido: {args[0] if args else ''!r}")
        if any(token in _FORBIDDEN_GIT_TOKENS for token in args):
            raise ValueError(f"git read-only: argumento de escritura no permitido: {list(args)}")
        import subprocess

        hardened: list[str] = ["git"]
        for override in _GIT_READ_HARDENING:
            hardened.extend(("-c", override))
        hardened.extend(args)
        if args and args[0] == "diff":
            hardened.extend(("--no-textconv", "--no-ext-diff"))
        proc = subprocess.run(
            hardened,
            cwd=str(self._root),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=20,
            check=False,
            env=_git_read_env(),
        )
        return proc.stdout

    def current_branch(self) -> str:
        return self._runner(("rev-parse", "--abbrev-ref", "HEAD")).strip()

    def status(self) -> GitStatus:
        branch = self.current_branch()
        staged: list[str] = []
        unstaged: list[str] = []
        untracked: list[str] = []
        for line in self._runner(("status", "--porcelain")).splitlines():
            if len(line) < 3:
                continue
            code, path = line[:2], line[3:].strip()
            if code == "??":
                untracked.append(path)
                continue
            if code[0] not in {" ", "?"}:
                staged.append(path)
            if code[1] not in {" ", "?"}:
                unstaged.append(path)
        return GitStatus(branch, tuple(staged), tuple(unstaged), tuple(untracked))

    def changed_files(self) -> list[str]:
        status = self.status()
        return list(dict.fromkeys([*status.staged, *status.unstaged, *status.untracked]))

    def diff_summary(self) -> str:
        return redact_sensitive_text(self._runner(("diff", "--stat")), 8000)

    def recent_commits(self, limit: int = 10) -> list[str]:
        out = self._runner(("log", f"-{max(1, int(limit))}", "--oneline"))
        return [redact_sensitive_text(line.strip()) for line in out.splitlines() if line.strip()]

    def worktrees(self) -> list[GitWorktree]:
        return _parse_worktree_porcelain(
            self._runner(("worktree", "list", "--porcelain")),
            current_root=str(self._root),
        )

    def worktrees_payload(self) -> JsonDict:
        items = [item.to_dict() for item in self.worktrees()]
        return {
            "schema": "nexo.git_worktrees",
            "version": "1.0",
            "local_only": True,
            "read_only": True,
            "worktrees": items,
            "summary": {
                "total": len(items),
                "current": sum(1 for item in items if bool(item.get("current", False))),
                "detached": sum(1 for item in items if bool(item.get("detached", False))),
                "bare": sum(1 for item in items if bool(item.get("bare", False))),
            },
        }


def _parse_worktree_porcelain(output: str, *, current_root: str = "") -> list[GitWorktree]:
    records: list[dict[str, object]] = []
    current: dict[str, object] = {}
    for raw_line in str(output or "").splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                records.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            if current:
                records.append(current)
            current = {"path": value}
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif key == "detached":
            current["detached"] = True
        elif key == "bare":
            current["bare"] = True
    if current:
        records.append(current)
    normalized_current = _norm_path(current_root)
    worktrees: list[GitWorktree] = []
    for record in records:
        path = str(record.get("path", "") or "")
        worktrees.append(
            GitWorktree(
                path=path,
                head=str(record.get("head", "") or ""),
                branch=str(record.get("branch", "") or ""),
                detached=bool(record.get("detached", False)),
                bare=bool(record.get("bare", False)),
                current=bool(normalized_current and _norm_path(path) == normalized_current),
            )
        )
    return worktrees


def _norm_path(value: str) -> str:
    if not value:
        return ""
    from pathlib import Path

    try:
        return str(Path(value).resolve()).lower()
    except OSError:
        return str(value).lower()


def managed_worktree_root(project_root: str | os.PathLike[str]) -> Path:
    root = Path(project_root).resolve()
    return root.parent / f"{root.name}.worktrees"


def plan_managed_worktree_add(
    project_root: str | os.PathLike[str],
    branch: str,
    *,
    base_ref: str = "HEAD",
    name: str = "",
) -> GitWorktreePlan:
    safe_branch = validate_worktree_ref(branch, field="branch")
    safe_base = validate_worktree_ref(base_ref or "HEAD", field="base_ref")
    root = managed_worktree_root(project_root).resolve()
    slug = _worktree_slug(name or safe_branch)
    path = _managed_worktree_path(root, slug)
    argv = ("git", "worktree", "add", "-b", safe_branch, str(path), safe_base)
    return GitWorktreePlan(
        action="add",
        path=str(path),
        branch=safe_branch,
        name=slug,
        base_ref=safe_base,
        argv=argv,
        managed_root=str(root),
    )


def plan_managed_worktree_remove(
    project_root: str | os.PathLike[str],
    target: str,
) -> GitWorktreePlan:
    root = managed_worktree_root(project_root).resolve()
    path = resolve_managed_worktree_target(project_root, target)
    argv = ("git", "worktree", "remove", str(path))
    return GitWorktreePlan(
        action="remove",
        path=str(path),
        name=path.name,
        argv=argv,
        managed_root=str(root),
    )


def build_managed_worktree_cleanup_request(
    project_root: str | os.PathLike[str],
    worktree_name: str,
    *,
    job_id: str = "",
    terminal_status: str = "",
    reason: str = "job_terminal",
) -> JsonDict:
    """View-model de cleanup post-job; la ejecucion real debe recomputar el plan."""
    safe_name = validate_worktree_ref(worktree_name, field="worktree_name")
    plan = plan_managed_worktree_remove(project_root, safe_name)
    payload = plan.to_dict()
    payload.update(
        {
            "status": "pending_confirmation",
            "reason": reason,
            "job_id": str(job_id or ""),
            "terminal_status": str(terminal_status or ""),
            "origin": "runtime_finalizer",
            "risk_class": RiskClass.SHELL_GIT_WRITE.value,
            "cleanup_available": True,
        }
    )
    return payload


def resolve_managed_worktree_target(project_root: str | os.PathLike[str], target: str) -> Path:
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("target de worktree requerido.")
    root = managed_worktree_root(project_root).resolve()
    candidate = Path(raw)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = _managed_worktree_path(root, _worktree_slug(raw))
    _ensure_under_managed_root(root, resolved)
    return resolved


def is_managed_worktree_path(project_root: str | os.PathLike[str], value: str) -> bool:
    try:
        root = managed_worktree_root(project_root).resolve()
        candidate = Path(str(value or "")).resolve()
        _ensure_under_managed_root(root, candidate)
    except (OSError, ValueError):
        return False
    return True


def validate_worktree_ref(value: str, *, field: str = "ref") -> str:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"{field} requerido.")
    if raw.startswith("-") or raw.endswith("/") or raw.endswith("."):
        raise ValueError(f"{field} invalido para worktree.")
    if (
        ".." in raw
        or "//" in raw
        or "@{" in raw
        or "\\" in raw
        or raw.endswith(".lock")
        or not _SAFE_GIT_REF_RE.match(raw)
    ):
        raise ValueError(f"{field} invalido para worktree.")
    return raw


def _worktree_slug(value: str) -> str:
    raw = str(value or "").strip().replace("/", "-")
    slug = _SAFE_WORKTREE_NAME_RE.sub("-", raw).strip(".-_")
    if not slug:
        raise ValueError("nombre de worktree invalido.")
    return slug[:72]


def _managed_worktree_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    _ensure_under_managed_root(root, path)
    if path == root:
        raise ValueError("path de worktree invalido.")
    return path


def _ensure_under_managed_root(root: Path, path: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("worktree fuera del directorio gestionado por Nexo.") from exc
    if path == root:
        # El directorio frontera EN SI mismo no es un worktree gestionado: aceptarlo
        # dejaria que `remove <repo>.worktrees` (o variantes que colapsan al root)
        # pasara la revalidacion. Consistente con _managed_worktree_path.
        raise ValueError("worktree invalido: es el directorio gestionado, no un worktree.")


def generate_pr_description(
    *,
    branch: str,
    commits: Sequence[str],
    changed_files: Sequence[str],
    objective: str = "",
    base: str = "main",
) -> str:
    lines = [
        f"# {objective.strip() or branch}",
        "",
        f"Rama: `{branch}` -> `{base}`",
        "",
        "## Resumen",
        (objective.strip() or "Cambios en la rama actual."),
        "",
        "## Archivos cambiados",
        *([f"- `{path}`" for path in changed_files] or ["- (ninguno)"]),
        "",
        "## Commits",
        *([f"- {commit}" for commit in commits] or ["- (ninguno)"]),
        "",
        "## Checklist",
        "- [ ] Tests verdes",
        "- [ ] Diff revisado",
        "- [ ] Sin secretos",
    ]
    return redact_sensitive_text("\n".join(lines), 20000)


def review_comment_drafts(diff_view: JsonDict) -> list[JsonDict]:
    """Build review-comment DRAFTS from a diff view-model. Never sent."""
    drafts: list[JsonDict] = []
    for file in diff_view.get("files", []) or []:
        if not isinstance(file, dict):
            continue
        risk = str(file.get("risk_class", ""))
        if file.get("sensitive") or risk in {"FILE_DELETE"}:
            path = redact_sensitive_text(str(file.get("path", "")))
            drafts.append(
                {
                    "file": path,
                    "severity": "high" if file.get("sensitive") else "medium",
                    "draft": redact_sensitive_text(f"Revisar con cuidado `{path}` ({risk})."),
                    "sent": False,
                }
            )
    return drafts


@dataclass(frozen=True)
class PullRequestDraft:
    title: str
    body: str
    base: str = "main"
    head: str = ""

    def to_dict(self) -> JsonDict:
        return {"title": self.title, "body": self.body, "base": self.base, "head": self.head}


@runtime_checkable
class GitHubProvider(Protocol):
    name: str

    def create_pull_request(self, draft: PullRequestDraft) -> JsonDict: ...

    def read_context_item(self, resource_path: str, *, approved: bool, display_name: str = "") -> ContextItem: ...


class FakeGitHubProvider:
    """In-memory GitHub provider for tests. No network, no push."""

    name = "fake_github"

    def __init__(self) -> None:
        self.created: list[JsonDict] = []

    def create_pull_request(self, draft: PullRequestDraft) -> JsonDict:
        record = {"number": len(self.created) + 1, **draft.to_dict(), "state": "draft", "provider": self.name}
        self.created.append(record)
        return record

    def read_context_item(self, resource_path: str, *, approved: bool, display_name: str = "") -> ContextItem:
        if not approved:
            raise GitApprovalRequired("leer GitHub remoto requiere aprobacion humana explicita")
        raw = json.dumps({"resource": resource_path, "provider": self.name}, sort_keys=True)
        return _github_payload_to_context_item(
            raw,
            url=f"fake://github/{resource_path.strip('/')}",
            resource_path=resource_path,
            display_name=display_name or resource_path,
            repository="fake/local",
            provider=self.name,
        )


class CloudGitHubProvider:
    """Real GitHub - disabled by default, token resolver/env-backed, no git push."""

    name = "github"

    def __init__(
        self,
        *,
        enabled: bool = False,
        token_resolver: Callable[[], str] | None = None,
        repository: str = "",
        request: GitHubRequest | None = None,
        api_base: str = "https://api.github.com",
    ) -> None:
        self.enabled = bool(enabled)
        self._resolve_token = token_resolver or _env_github_token
        self.repository = repository or os.getenv("NEXO_GITHUB_REPOSITORY", "") or os.getenv("GITHUB_REPOSITORY", "")
        self.api_base = api_base.rstrip("/")
        self._request = request or _urllib_json_request

    def create_pull_request(self, draft: PullRequestDraft, *, egress_grant: EgressGrant | None = None) -> JsonDict:
        if is_privacy_strict():
            raise GitRemoteError("CloudGitHubProvider bloqueado por privacy_strict")
        if not self.enabled:
            raise GitRemoteError("CloudGitHubProvider deshabilitado por defecto (connector opt-in)")
        active_grant = egress_grant or EgressGrant(
            component="web_github",
            destination=self.api_base,
            purpose="github_create_draft_pr",
            data_categories=("repo_metadata", "code_snippets", "release_metadata"),
            expires_at=time.time() + 60.0,
        )
        allowed, reason = authorize_component_egress(
            active_grant,
            privacy_strict=is_privacy_strict(),
            category="repo_metadata",
            channel="web_github",
            destination=self.api_base,
            consume=True,
        )
        if not allowed:
            raise GitRemoteError(f"CloudGitHubProvider egreso bloqueado ({reason})")
        token = self._resolve_token()
        if not token:
            raise GitRemoteError("sin token de GitHub configurado (accion remota bloqueada)")
        if not _valid_repository(self.repository):
            raise GitRemoteError("repositorio GitHub no configurado como owner/repo")
        if not draft.head:
            raise GitRemoteError("draft PR requiere head branch explicita; el conector no hace git push")
        payload = {
            "title": draft.title,
            "body": draft.body,
            "base": draft.base,
            "head": draft.head,
            "draft": True,
        }
        return self._request(
            "POST",
            f"{self.api_base}/repos/{self.repository}/pulls",
            _github_headers(token),
            json.dumps(payload).encode("utf-8"),
        )

    def read_context_item(
        self,
        resource_path: str,
        *,
        approved: bool,
        display_name: str = "",
        egress_grant: EgressGrant | None = None,
    ) -> ContextItem:
        if not approved:
            raise GitApprovalRequired("leer GitHub remoto requiere aprobacion humana explicita")
        if is_privacy_strict():
            raise GitRemoteError("CloudGitHubProvider bloqueado por privacy_strict")
        if not self.enabled:
            raise GitRemoteError("CloudGitHubProvider deshabilitado por defecto (connector opt-in)")
        active_grant = egress_grant or EgressGrant(
            component="web_github",
            destination=self.api_base,
            purpose="github_read_context_item",
            data_categories=("repo_metadata", "code_snippets", "prompts"),
            expires_at=time.time() + 60.0,
        )
        allowed, reason = authorize_component_egress(
            active_grant,
            privacy_strict=is_privacy_strict(),
            category="code_snippets",
            channel="web_github",
            destination=self.api_base,
            consume=True,
        )
        if not allowed:
            raise GitRemoteError(f"CloudGitHubProvider egreso bloqueado ({reason})")
        token = self._resolve_token()
        if not token:
            raise GitRemoteError("sin token de GitHub configurado (lectura remota bloqueada)")
        if not _valid_repository(self.repository):
            raise GitRemoteError("repositorio GitHub no configurado como owner/repo")
        clean_resource = resource_path.strip().lstrip("/")
        if not clean_resource or ".." in clean_resource:
            raise GitRemoteError("resource_path GitHub invalido")
        url = f"{self.api_base}/repos/{self.repository}/{clean_resource}"
        payload = self._request("GET", url, _github_headers(token), None)
        raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        return _github_payload_to_context_item(
            raw,
            url=url,
            resource_path=clean_resource,
            display_name=display_name or clean_resource,
            repository=self.repository,
            provider=self.name,
        )


@dataclass
class GitAudit:
    entries: list[str] = field(default_factory=list)

    def record(self, message: str) -> None:
        self.entries.append(redact_sensitive_text(message))


class GitWorkflowDispatcher:
    """Gates remote git actions behind explicit approval. Never pushes."""

    def __init__(self, provider: GitHubProvider, *, audit: GitAudit | None = None) -> None:
        self._provider = provider
        self.audit = audit or GitAudit()

    def create_pull_request(self, draft: PullRequestDraft, *, approved: bool) -> JsonDict:
        self.audit.record(f"pr_request title={draft.title} provider={self._provider.name}")
        if not approved:
            self.audit.record("blocked: approval required")
            raise GitApprovalRequired("la accion remota (crear PR) requiere aprobacion humana explicita")
        safe_draft = PullRequestDraft(
            title=redact_sensitive_text(draft.title),
            body=redact_sensitive_text(draft.body, 20000),
            base=draft.base,
            head=redact_sensitive_text(draft.head),
        )
        try:
            record = self._provider.create_pull_request(safe_draft)
        except GitRemoteError as exc:
            self.audit.record(f"provider_blocked: {exc}")
            return {"status": "blocked", "reason": redact_sensitive_text(str(exc)), "provider": self._provider.name}
        safe_record = _redact_json_value(record)
        self.audit.record(f"pr_created number={record.get('number')}")
        return {"status": "created", **safe_record}

    def read_context_item(self, resource_path: str, *, approved: bool, display_name: str = "") -> ContextItem:
        self.audit.record(f"context_read provider={self._provider.name} resource={resource_path}")
        if not approved:
            self.audit.record("blocked: approval required for remote read")
            raise GitApprovalRequired("leer GitHub remoto requiere aprobacion humana explicita")
        try:
            item = self._provider.read_context_item(resource_path, approved=True, display_name=display_name)
        except GitRemoteError as exc:
            self.audit.record(f"provider_blocked: {exc}")
            raise
        self.audit.record(f"context_item_created id={item.id}")
        return item


def _env_github_token() -> str:
    return os.getenv("NEXO_GITHUB_TOKEN", "") or os.getenv("GITHUB_TOKEN", "")


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "nexo-local-first",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    default = {"http": 80, "https": 443}.get(parts.scheme)
    try:
        port = parts.port or default
    except ValueError:
        port = None
    return parts.scheme.lower(), (parts.hostname or "").lower(), port


def _resolve_git_target(url: str) -> tuple[str, tuple[_AddrInfo, ...]]:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme in {"http", "https"} and host:
        try:
            literal = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            literal = None
        if literal is not None and literal.is_loopback:
            # Solo IP literal loopback directa (tests locales en 127.0.0.1 / ::1);
            # cualquier nombre DNS pasa por _resolve_public_addresses y IP pinning.
            port = parts.port or (443 if parts.scheme == "https" else 80)
            family = socket.AF_INET6 if literal.version == 6 else socket.AF_INET
            sockaddr = (str(literal), port, 0, 0) if family == socket.AF_INET6 else (str(literal), port)
            return host, ((family, int(socket.SOCK_STREAM), 0, "", sockaddr),)
    resolved_host, _port, infos = _resolve_public_addresses(url)
    return resolved_host, infos


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Sigue redirecciones solo dentro del mismo origen; el Bearer nunca cambia de host.

    GitHub devuelve 301 legitimos al renombrar repos (dentro de api.github.com). Si el destino
    cambia de esquema, host o puerto no se reenvia nada: la peticion termina en HTTPError.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        if _origin(req.full_url) != _origin(resolved_url):
            return None
        redirected = super().redirect_request(req, fp, code, msg, headers, resolved_url)
        if redirected is None:
            return None
        if req in _PINNED_TARGETS:
            _PINNED_TARGETS[redirected] = _resolve_git_target(redirected.full_url)
        return redirected


_GITHUB_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _PinnedHTTPHandler(),
    _PinnedHTTPSHandler(),
    _SameOriginRedirectHandler(),
)


def _urllib_json_request(method: str, url: str, headers: dict[str, str], body: bytes | None) -> JsonDict:
    try:
        target = _resolve_git_target(url)
    except RuntimeError as exc:
        raise GitRemoteError(f"GitHub API bloqueada: {exc}") from exc
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    _PINNED_TARGETS[req] = target
    try:
        with _GITHUB_OPENER.open(req, timeout=20) as resp:
            raw = resp.read(1_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        payload = exc.read(16_000).decode("utf-8", "replace")
        raise GitRemoteError(f"GitHub API HTTP {exc.code}: {redact_sensitive_text(payload, 600)}") from exc
    except (urllib.error.URLError, RuntimeError, OSError) as exc:
        reason = type(exc.reason).__name__ if isinstance(exc, urllib.error.URLError) else type(exc).__name__
        raise GitRemoteError(f"GitHub API no disponible: {reason}") from exc
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise GitRemoteError("GitHub API devolvio JSON invalido") from exc
    if not isinstance(parsed, dict):
        return {"items": parsed}
    return parsed


def _github_payload_to_context_item(
    raw: str,
    *,
    url: str,
    resource_path: str,
    display_name: str,
    repository: str,
    provider: str,
) -> ContextItem:
    raw_bytes = raw.encode("utf-8", "replace")
    redacted = redact_sensitive_text(raw, 20_000)
    secrets = count_secrets(raw)
    return ContextItem(
        id=new_context_id(),
        kind=ContextKind.TOOL_OUTPUT.value,
        origin=ContextOrigin.TOOL.value,
        display_name=redact_sensitive_text(display_name, 300),
        uri=redact_sensitive_text(url, 500),
        mime_type="application/json",
        size_bytes=len(raw_bytes),
        sha256=sha256_hex(raw_bytes),
        trust_level=TrustLevel.EXTERNAL.value,
        risk_class=RiskClass.READ_ONLY.value,
        redaction_status=RedactionStatus.REDACTED.value if secrets else RedactionStatus.CLEAN.value,
        extraction_status=ExtractionStatus.EXTRACTED.value,
        token_estimate=approx_tokens(redacted),
        secrets_found=secrets,
        sanitized_preview=redacted[:2000],
        provenance={
            "provider": provider,
            "repository": repository,
            "resource_path": resource_path,
            "source": "github_api",
        },
        metadata={"citations": [redact_sensitive_text(url, 500)]},
    )


def _valid_repository(value: str) -> bool:
    parts = str(value or "").split("/")
    return len(parts) == 2 and all(part.strip() and ".." not in part for part in parts)


def _redact_json_value(value: object) -> JsonDict:
    if isinstance(value, dict):
        return {str(key): _redact_nested(item) for key, item in value.items()}
    return {"value": _redact_nested(value)}


def _redact_nested(value: object) -> object:
    # NX-11: traversal canonico. Ademas de redactar strings, ahora censura las
    # claves de redaction.SENSITIVE_PAYLOAD_KEYS (fail-closed: una respuesta de
    # API con "content" no llega cruda a la auditoria git).
    return redact_payload_tree(value)
