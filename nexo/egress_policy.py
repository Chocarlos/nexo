"""Central Q1-A egress policy, grant contracts, and 6-channel posture assessment."""

from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from nexo.execution_isolation import (
    ExecutionIsolation,
    isolation_required,
    sandbox_host_on_approval,
    sandbox_mode,
)
from nexo.models import _is_local_base_url, cloud_capability_allowed
from nexo.provider_egress import validate_cloud_destination
from nexo.redaction import redact_sensitive_text

EGRESS_CHANNELS: tuple[str, ...] = (
    "provider",
    "web_github",
    "mcp",
    "hooks",
    "subprocesses",
    "telemetry",
)

VALID_DATA_CATEGORIES: frozenset[str] = frozenset(
    {
        "prompts",
        "prompt_text",
        "code_snippets",
        "file_paths",
        "tool_outputs",
        "repo_metadata",
        "search_queries",
        "release_metadata",
    }
)

_PROJECT_CONTEXT_CATEGORIES: frozenset[str] = frozenset(
    {
        "code_snippets",
        "file_paths",
        "tool_outputs",
        "repo_metadata",
    }
)


def is_privacy_strict(environ: Mapping[str, str] | None = None, *, privacy_mode: str | None = None) -> bool:
    """Return True when ``privacy_strict`` forbids all external egress."""
    if privacy_mode is not None:
        raw = privacy_mode
    else:
        env = environ if environ is not None else os.environ
        raw = env.get("NEXO_MODEL_PRIVACY_MODE", "")
    return str(raw).strip().lower() == "privacy_strict"


def normalize_egress_destination(value: str) -> str:
    """Validate and canonicalize a destination hostname or URL (scheme, host, default port)."""
    raw = str(value or "").strip()
    if not raw or any(
        ord(ch) < 32 or ord(ch) == 0x7F or ch.isspace() or unicodedata.category(ch) == "Cf" for ch in raw
    ):
        raise ValueError("destino de egreso invalido")
    if "://" in raw:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if (
            scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError("destino de egreso invalido")
        hostname = parts.hostname.lower()
        host_fmt = f"[{hostname}]" if ":" in hostname else hostname
        try:
            port = parts.port
        except ValueError as exc:
            raise ValueError("destino de egreso invalido") from exc
        if port is not None and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
            netloc = f"{host_fmt}:{port}"
        else:
            netloc = host_fmt
        origin = urlunsplit((scheme, netloc, "", "", ""))
        validate_cloud_destination(origin)
        clean_path = (parts.path or "").rstrip("/")
        if (
            "\\" in clean_path
            or clean_path.startswith("//")
            or any(segment in {".", ".."} for segment in clean_path.split("/"))
            or re.search(r"(?:^|/)[A-Za-z]:", clean_path)
        ):
            raise ValueError("destino de egreso invalido")
        candidate = urlunsplit((scheme, netloc, clean_path, "", ""))
        if len(candidate) > 2048 or redact_sensitive_text(candidate) != candidate:
            raise ValueError("destino de egreso invalido")
        return candidate
    if "/" in raw or ":" in raw:
        raise ValueError("destino de egreso invalido")
    return raw.lower()


def _validate_destination(value: str) -> str:
    return normalize_egress_destination(value)


def egress_destinations_match(granted: str, requested: str) -> bool:
    """Return True when *requested* is within the normalized *granted* destination."""
    try:
        norm_granted = normalize_egress_destination(granted)
        norm_requested = normalize_egress_destination(requested)
    except ValueError:
        return False
    if "://" not in norm_granted:
        req_host = (urlsplit(norm_requested).hostname or norm_requested) if "://" in norm_requested else norm_requested
        return req_host.lower() == norm_granted.lower()
    if "://" not in norm_requested:
        return False
    g_parts = urlsplit(norm_granted)
    r_parts = urlsplit(norm_requested)
    if (g_parts.scheme, g_parts.netloc) != (r_parts.scheme, r_parts.netloc):
        return False
    g_path = g_parts.path.rstrip("/")
    if not g_path:
        return True
    r_path = r_parts.path.rstrip("/")
    return r_path == g_path or r_path.startswith(f"{g_path}/")


def _epoch_to_iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_expires_at(value: float | int | str) -> float:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("expires_at de egreso invalido")
        parsed = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        epoch = parsed.timestamp()
    else:
        epoch = float(value)
    if epoch <= 0:
        raise ValueError("expires_at de egreso invalido")
    return epoch


@dataclass(frozen=True)
class EgressGrant:
    """Q1-A explicit per-component egress grant with destination, purpose, categories, and TTL."""

    destination: str
    purpose: str
    data_categories: tuple[str, ...]
    expires_at: float | str
    component: str = "cloud"
    limit: int | None = None
    used: int = 0
    enforceable: bool = True
    session_id: str = ""
    project_id: str = ""
    _expires_epoch: float = field(init=False, repr=False, compare=False)
    _quota_lock: threading.RLock = field(init=False, default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        component = str(self.component or "").strip().lower()
        if not component or len(component) > 64 or any(ord(ch) < 32 or ch.isspace() for ch in component):
            raise ValueError("componente de grant de egreso invalido")
        object.__setattr__(self, "component", component)
        object.__setattr__(self, "destination", _validate_destination(self.destination))

        purpose = " ".join(str(self.purpose or "").split())[:200]
        if not purpose:
            raise ValueError("el grant de egreso requiere un proposito explicito")
        object.__setattr__(self, "purpose", purpose)

        if isinstance(self.data_categories, str):
            raise ValueError("data_categories debe ser una secuencia de categorias")
        categories = tuple(str(item).strip().lower() for item in self.data_categories if str(item).strip())
        if not categories or any(cat not in VALID_DATA_CATEGORIES for cat in categories):
            raise ValueError("categorias de datos de egreso invalidas")
        object.__setattr__(self, "data_categories", categories)

        epoch = _parse_expires_at(self.expires_at)
        object.__setattr__(self, "_expires_epoch", epoch)

        if self.limit is not None and int(self.limit) < 1:
            raise ValueError("limit de egreso debe ser >= 1")
        if self.limit is not None:
            object.__setattr__(self, "limit", int(self.limit))
        if int(self.used) < 0:
            raise ValueError("used de egreso no puede ser negativo")
        object.__setattr__(self, "used", int(self.used))
        object.__setattr__(self, "enforceable", bool(self.enforceable))
        object.__setattr__(self, "session_id", str(self.session_id or "").strip())
        object.__setattr__(self, "project_id", str(self.project_id or "").strip())

    def is_expired(self, now: float | None = None) -> bool:
        current = time.time() if now is None else float(now)
        return current >= self._expires_epoch

    def can_carry_project_context(self) -> bool:
        """DU-1/Q1-A: unenforceable components may never carry project context."""
        return self.enforceable

    def to_dict(self) -> dict[str, object]:
        with self._quota_lock:
            used_count = self.used
        return {
            "component": self.component,
            "destination": redact_sensitive_text(self.destination, 200),
            "purpose": redact_sensitive_text(self.purpose, 200),
            "data_categories": list(self.data_categories),
            "expires_at": _epoch_to_iso(self._expires_epoch),
            "limit": self.limit,
            "used": used_count,
            "enforceable": self.enforceable,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "project_context_allowed": self.can_carry_project_context(),
        }


def _channel_matches(granted_component: str, requested_channel: str) -> bool:
    req = str(requested_channel or "").strip().lower()
    if granted_component == req:
        return True
    return req == "provider" and granted_component == "cloud"


def authorize_component_egress(
    grant: EgressGrant | None,
    *,
    privacy_strict: bool,
    category: str,
    now: float | None = None,
    channel: str | None = None,
    destination: str | None = None,
    session_id: str | None = None,
    project_id: str | None = None,
    consume: bool = False,
    require_scope_binding: bool = False,
) -> tuple[bool, str]:
    """Evaluate a component egress attempt against privacy_strict, scope, expiry, quota, and enforceability."""
    if privacy_strict:
        return False, "blocked_by_privacy_strict"
    if grant is None:
        return False, "missing_egress_grant"
    lock_ctx = cast(
        AbstractContextManager[object],
        grant._quota_lock if hasattr(grant, "_quota_lock") else nullcontext(),
    )
    with lock_ctx:
        if channel is not None and not _channel_matches(grant.component, channel):
            return False, f"channel_mismatch:{grant.component}"
        if destination is not None and not egress_destinations_match(grant.destination, destination):
            return False, "destination_mismatch"
        if require_scope_binding and not grant.session_id:
            return False, "missing_session_binding"
        if session_id is not None and grant.session_id and grant.session_id != str(session_id).strip():
            return False, "session_mismatch"
        if require_scope_binding and not grant.project_id:
            return False, "missing_project_binding"
        if project_id is not None and grant.project_id and grant.project_id != str(project_id).strip():
            return False, "project_mismatch"
        if grant.is_expired(now):
            return False, "egress_grant_expired"
        if grant.limit is not None and grant.used >= grant.limit:
            return False, "egress_grant_limit_reached"
        normalized_cat = str(category or "").strip().lower()
        if normalized_cat not in VALID_DATA_CATEGORIES or normalized_cat not in grant.data_categories:
            return False, f"category_not_granted:{normalized_cat or 'unknown'}"
        if normalized_cat in _PROJECT_CONTEXT_CATEGORIES and not grant.can_carry_project_context():
            return False, "unenforceable_component_project_context_denied"
        if consume:
            object.__setattr__(grant, "used", grant.used + 1)
    return True, "allowed"


def context_item_egress_category(item: object) -> str:
    """Classify a ContextItem into its Q1-A egress data category from provenance/kind/path."""
    kind = str(getattr(item, "kind", "") or "").strip().lower()
    origin = str(getattr(item, "origin", "") or "").strip().lower()
    path = str(getattr(item, "path", "") or "").strip()
    provenance = getattr(item, "provenance", None)
    prov_source = str(provenance.get("source", "") or "").strip().lower() if isinstance(provenance, Mapping) else ""
    if kind in {"tool", "tool_output", "command", "test"} or prov_source in {"tool", "shell", "mcp"}:
        return "tool_outputs"
    if kind in {"repo", "git", "diff", "inventory"} or prov_source in {"git", "repo", "inventory"}:
        return "repo_metadata"
    if kind in {"search", "query"} or prov_source == "search":
        return "search_queries"
    if (
        path
        or kind in {"file", "symbol", "snippet", "code", "attachment"}
        or origin in {"workspace", "project", "repository", "git", "github", "tool"}
        or prov_source in {"workspace", "project", "repository", "file", "symbol"}
    ):
        return (
            "code_snippets"
            if getattr(item, "content_ref", "") or getattr(item, "sanitized_preview", "")
            else "file_paths"
        )
    return "prompts"


def filter_context_items_for_egress(
    items: Sequence[Any],
    *,
    grant: EgressGrant | None,
    privacy_strict: bool,
    channel: str | None = None,
    destination: str | None = None,
    session_id: str | None = None,
    project_id: str | None = None,
    now: float | None = None,
) -> tuple[tuple[Any, ...], tuple[dict[str, str], ...]]:
    """Filter ContextItems by provenance, redaction, enforceability, and grant categories."""
    kept: list[Any] = []
    dropped: list[dict[str, str]] = []
    for item in items:
        item_id = str(getattr(item, "id", "") or "")
        redaction_status = str(getattr(item, "redaction_status", "") or "").strip().lower()
        if bool(getattr(item, "requires_approval", False)) or redaction_status == "blocked":
            dropped.append({"id": item_id, "reason": "context_item_blocked"})
            continue
        category = context_item_egress_category(item)
        allowed, reason = authorize_component_egress(
            grant,
            privacy_strict=privacy_strict,
            category=category,
            now=now,
            channel=channel,
            destination=destination,
            session_id=session_id,
            project_id=project_id,
            consume=False,
        )
        if not allowed:
            dropped.append({"id": item_id, "reason": reason})
            continue
        kept.append(item)
    return tuple(kept), tuple(dropped)


@dataclass(frozen=True)
class ChannelPosture:
    """Honest runtime egress posture for a single Q1-A channel."""

    channel: str
    status: str  # blocked | local_only | contained | opt_in | uncontained
    contained: bool
    egress_possible: bool
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "contained": self.contained,
            "egress_possible": self.egress_possible,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class EgressPosture:
    """Six-channel egress summary and honest sovereignty classification."""

    sovereignty_mode: str  # local_strict | local_uncontained | local_first | egress_opt_in
    local_strict: bool
    privacy_strict: bool
    cloud_enabled_by_installation: bool
    effective_web_level: str
    sandbox_mode: str
    isolation_kind: str
    can_execute_untrusted: bool
    channels: Mapping[str, ChannelPosture]
    daemon_contained: bool | None = None
    egress_confirmation_required: bool = True
    egress_scope: str = "local_only"

    def to_dict(self) -> dict[str, object]:
        return {
            "sovereignty_mode": self.sovereignty_mode,
            "local_strict": self.local_strict,
            "model_privacy_mode": "privacy_strict" if self.privacy_strict else "local_first",
            "cloud_enabled_by_installation": self.cloud_enabled_by_installation,
            "effective_web_level": self.effective_web_level,
            "sandbox_mode": self.sandbox_mode,
            "isolation_kind": self.isolation_kind,
            "can_execute_untrusted": self.can_execute_untrusted,
            "daemon_contained": self.daemon_contained,
            "egress_confirmation_required": self.egress_confirmation_required,
            "egress_scope": self.egress_scope,
            "channels": {name: self.channels[name].to_dict() for name in EGRESS_CHANNELS},
        }


def _extract_isolation_flags(
    isolation: Mapping[str, Any] | ExecutionIsolation | None,
) -> tuple[str, bool, bool]:
    if isolation is None:
        return "unprobed", False, False
    if isinstance(isolation, ExecutionIsolation):
        return isolation.kind, bool(isolation.can_execute_untrusted), bool(isolation.net_isolated)
    kind = str(isolation.get("kind") or "none")
    can_untrusted = bool(isolation.get("can_execute_untrusted", False))
    net_iso = bool(isolation.get("net_isolated", False))
    return kind, can_untrusted, net_iso


def _local_ollama_only(ollama_base_url: str) -> bool:
    try:
        return _is_local_base_url(ollama_base_url)
    except ValueError:
        return False


def _assess_provider_channel(
    *,
    strict: bool,
    cloud_enabled: bool,
    ollama_base_url: str,
    daemon_contained: bool | None = None,
) -> ChannelPosture:
    local_ollama = _local_ollama_only(ollama_base_url)
    if strict:
        if cloud_enabled:
            return ChannelPosture("provider", "opt_in", False, True, "cloud habilitado unexpected en strict")
        if local_ollama and daemon_contained is False:
            return ChannelPosture(
                "provider",
                "uncontained",
                False,
                True,
                "Ollama loopback sin contencion de red demostrada del daemon",
            )
        detail = "Ollama loopback unicamente" if local_ollama else "Ollama remoto bloqueado por privacy_strict"
        return ChannelPosture("provider", "local_only" if local_ollama else "blocked", True, False, detail)
    if cloud_enabled:
        return ChannelPosture("provider", "opt_in", False, True, "cloud habilitado bajo politica de proyecto")
    if local_ollama:
        return ChannelPosture("provider", "local_only", True, False, "sin cloud fallback; Ollama loopback")
    return ChannelPosture("provider", "opt_in", False, True, "endpoint Ollama no loopback configurado")


def _assess_web_channel(
    *,
    strict: bool,
    effective_web_level: str,
    web_search_backend: str,
    web_search_url: str,
    github_enabled: bool,
) -> ChannelPosture:
    if strict:
        return ChannelPosture(
            "web_github", "blocked", True, False, "web/search/github/updater bloqueados por privacy_strict"
        )
    search = str(web_search_backend or "none").strip().lower()
    search_external = search == "brave" or (search == "searxng" and not _local_ollama_only(web_search_url))
    if effective_web_level != "off" or github_enabled or search_external:
        return ChannelPosture(
            "web_github", "opt_in", False, True, "herramientas web/buscador/GitHub habilitadas por opt-in"
        )
    if search == "searxng":
        return ChannelPosture("web_github", "local_only", True, False, "web off; SearXNG loopback unicamente")
    return ChannelPosture("web_github", "blocked", True, False, "web off, buscador none y GitHub deshabilitado")


def assess_egress_posture(
    *,
    privacy_mode: str = "local_first",
    allow_cloud_fallback: bool = False,
    web_access: str = "off",
    web_search_backend: str = "none",
    web_search_url: str = "",
    github_enabled: bool = False,
    ollama_base_url: str = "http://localhost:11434",
    risk_profile: str = "",
    sandbox_mode_value: str | None = None,
    isolation: Mapping[str, Any] | ExecutionIsolation | None = None,
    host_on_approval: bool | None = None,
    mcp_connected_count: int = 0,
    hooks_configured_count: int = 0,
    telemetry_enabled: bool = False,
    cloud_grants_active: int = 0,
    daemon_contained: bool | None = None,
) -> EgressPosture:
    """Compute honest Q1-A per-channel egress posture and sovereignty mode."""
    strict = is_privacy_strict(privacy_mode=privacy_mode)
    cloud_enabled = cloud_capability_allowed(privacy_mode=privacy_mode, allow_cloud_fallback=allow_cloud_fallback)
    effective_web = "off" if strict else (str(web_access or "off").strip().lower() or "off")
    sb_mode = sandbox_mode() if sandbox_mode_value is None else str(sandbox_mode_value).strip().lower() or "auto"
    host_bypass = sandbox_host_on_approval() if host_on_approval is None else bool(host_on_approval)
    iso_kind, can_untrusted, net_iso = _extract_isolation_flags(isolation)
    real_net_sandbox = can_untrusted and net_iso and not host_bypass

    provider = _assess_provider_channel(
        strict=strict,
        cloud_enabled=cloud_enabled,
        ollama_base_url=ollama_base_url,
        daemon_contained=daemon_contained,
    )
    web_github = _assess_web_channel(
        strict=strict,
        effective_web_level=effective_web,
        web_search_backend=web_search_backend,
        web_search_url=web_search_url,
        github_enabled=github_enabled,
    )

    if real_net_sandbox:
        mcp = ChannelPosture("mcp", "contained", True, False, f"aislamiento de red activo ({iso_kind})")
    elif strict:
        mcp = ChannelPosture(
            "mcp",
            "uncontained" if mcp_connected_count > 0 else "blocked",
            mcp_connected_count == 0,
            mcp_connected_count > 0,
            "MCP bloqueado en privacy_strict sin sandbox de red"
            if mcp_connected_count == 0
            else "MCP conectado sin sandbox de red",
        )
    else:
        mcp = ChannelPosture("mcp", "uncontained", False, True, f"sin sandbox de red ({iso_kind})")

    if strict or isolation_required(risk_profile):
        hooks = ChannelPosture(
            "hooks",
            "blocked",
            True,
            False,
            "hooks bloqueados sin aislamiento de red" if hooks_configured_count >= 0 else "bloqueado",
        )
    else:
        hooks = ChannelPosture("hooks", "uncontained", False, True, f"hooks en host cuando aprobados ({iso_kind})")

    if real_net_sandbox:
        subprocesses = ChannelPosture("subprocesses", "contained", True, False, f"net_isolated via {iso_kind}")
    else:
        reason = "host_on_approval activo" if host_bypass else f"sin aislamiento de red nativo ({iso_kind})"
        subprocesses = ChannelPosture("subprocesses", "uncontained", False, True, reason)

    telemetry_detail = "JSONL local unicamente (sin red)" if telemetry_enabled else "deshabilitada (solo JSONL local)"
    telemetry = ChannelPosture("telemetry", "local_only", True, False, telemetry_detail)

    channels = {
        "provider": provider,
        "web_github": web_github,
        "mcp": mcp,
        "hooks": hooks,
        "subprocesses": subprocesses,
        "telemetry": telemetry,
    }
    all_contained = all(item.contained and not item.egress_possible for item in channels.values())
    if strict:
        sovereignty_mode = "local_strict" if all_contained else "local_uncontained"
    elif (
        cloud_enabled
        or effective_web != "off"
        or github_enabled
        or cloud_grants_active > 0
        or web_github.egress_possible
    ):
        sovereignty_mode = "egress_opt_in"
    else:
        sovereignty_mode = "local_first"

    egress_scope = (
        f"cloud_enabled={cloud_enabled}, web={effective_web}, github={bool(github_enabled)}"
        if sovereignty_mode == "egress_opt_in"
        else ("blocked_or_contained" if (strict and all_contained) else "local_uncontained" if strict else "local_only")
    )
    return EgressPosture(
        sovereignty_mode=sovereignty_mode,
        local_strict=(strict and all_contained),
        privacy_strict=strict,
        cloud_enabled_by_installation=cloud_enabled,
        effective_web_level=effective_web,
        sandbox_mode=sb_mode,
        isolation_kind=iso_kind,
        can_execute_untrusted=can_untrusted,
        channels=channels,
        daemon_contained=daemon_contained,
        egress_confirmation_required=True,
        egress_scope=egress_scope,
    )


def authorize_cloud_profile_egress(
    profile: Any,
    *,
    scope: Any = None,
    privacy_mode: str | None = None,
    purpose: str = "llm_completion",
    expires_at: float | None = None,
    grant: EgressGrant | None = None,
    consume: bool = False,
) -> EgressGrant:
    """Validate and authorize a cloud ModelProfile through Q1-A egress policy."""
    session_id = str(getattr(scope, "conversation_id", "") or "")
    project_id = str(getattr(scope, "project_id", "") or "")
    provider_name = str(getattr(profile, "provider", "") or "").lower()
    destination = str(getattr(profile, "base_url", "") or "").strip() or (
        "https://api.anthropic.com" if provider_name == "anthropic" else "https://api.openai.com"
    )
    active = grant or EgressGrant(
        component="provider",
        destination=destination,
        purpose=purpose or "llm_completion",
        data_categories=("prompts", "prompt_text", "code_snippets", "file_paths", "tool_outputs", "repo_metadata"),
        expires_at=expires_at if expires_at is not None else (time.time() + 60.0),
        session_id=session_id,
        project_id=project_id,
        enforceable=True,
    )
    strict = is_privacy_strict(privacy_mode=privacy_mode)
    allowed, reason = authorize_component_egress(
        active,
        privacy_strict=strict,
        category="prompts",
        channel="provider",
        destination=destination,
        session_id=session_id or None,
        project_id=project_id or None,
        consume=consume,
    )
    if not allowed:
        raise ValueError(f"Egreso de modelo bloqueado ({reason}).")
    return active
