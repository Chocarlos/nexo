from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from nexo.redaction import redact_sensitive_text

NETWORK_POLICIES = {"deny", "ask", "ask_strict", "allow"}
NETWORK_TOOLS = {"web_search", "web_fetch", "docs_fetch", "package_metadata_lookup"}
OFFICIAL_DOC_HOSTS = {
    "docs.python.org",
    "developer.mozilla.org",
    "docs.github.com",
    "learn.microsoft.com",
    "docs.microsoft.com",
    "cloud.google.com",
    "kubernetes.io",
    "docs.docker.com",
    "docs.npmjs.com",
    "pip.pypa.io",
    "packaging.python.org",
}
OFFICIAL_DOC_SUFFIXES = (
    ".readthedocs.io",
    ".python.org",
)


@dataclass(frozen=True)
class NetworkPolicyDecision:
    tool: str
    policy: str
    allowed: bool
    requires_approval: bool
    reason: str
    url: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "policy": self.policy,
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "url": redact_sensitive_text(self.url, 400),
        }


@dataclass(frozen=True)
class NetworkPolicy:
    default: str = "deny"
    allow_docs: str = "ask"
    allow_package_registry: str = "ask"
    allow_arbitrary_web: str = "ask_strict"
    official_docs_only: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "default": self.default,
            "allow_docs": self.allow_docs,
            "allow_package_registry": self.allow_package_registry,
            "allow_arbitrary_web": self.allow_arbitrary_web,
            "official_docs_only": self.official_docs_only,
            "tools": sorted(NETWORK_TOOLS),
            "local_first": True,
        }

    def check(self, tool: str, *, url: str = "", approved: bool = False) -> NetworkPolicyDecision:
        normalized_tool = str(tool or "").strip().lower()
        if normalized_tool not in NETWORK_TOOLS:
            return NetworkPolicyDecision(
                tool=normalized_tool,
                policy="deny",
                allowed=False,
                requires_approval=False,
                reason="tool de red desconocida o no registrada",
                url=url,
            )
        policy = self._policy_for(normalized_tool)
        if policy == "deny":
            return NetworkPolicyDecision(
                tool=normalized_tool,
                policy=policy,
                allowed=False,
                requires_approval=False,
                reason="red deshabilitada por defecto en modo local-first",
                url=url,
            )
        if policy in {"ask", "ask_strict"} and not approved:
            return NetworkPolicyDecision(
                tool=normalized_tool,
                policy=policy,
                allowed=False,
                requires_approval=True,
                reason="requiere aprobacion explicita antes de usar red",
                url=url,
            )
        if normalized_tool == "docs_fetch" and self.official_docs_only and url and not _looks_like_official_docs(url):
            return NetworkPolicyDecision(
                tool=normalized_tool,
                policy=policy,
                allowed=False,
                requires_approval=True,
                reason="docs_fetch prioriza documentacion oficial; URL no clasificada como oficial",
                url=url,
            )
        return NetworkPolicyDecision(
            tool=normalized_tool,
            policy=policy,
            allowed=True,
            requires_approval=False,
            reason="red aprobada explicitamente bajo politica local-first",
            url=url,
        )

    def _policy_for(self, tool: str) -> str:
        if tool == "docs_fetch":
            return _valid_policy(self.allow_docs)
        if tool == "package_metadata_lookup":
            return _valid_policy(self.allow_package_registry)
        if tool in {"web_search", "web_fetch"}:
            return _valid_policy(self.allow_arbitrary_web)
        return _valid_policy(self.default)


def default_network_policy() -> NetworkPolicy:
    return NetworkPolicy()


def _valid_policy(policy: str) -> str:
    normalized = str(policy or "").strip().lower()
    return normalized if normalized in NETWORK_POLICIES else "deny"


def _looks_like_official_docs(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host in OFFICIAL_DOC_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in OFFICIAL_DOC_SUFFIXES)
