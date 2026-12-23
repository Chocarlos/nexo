"""Host-mediated approval broker for MCP write/risky tools (GAP-NEXO-008).

MCP `tools/call` is stateless and the model must never be able to approve its own
writes. This broker turns an opaque "blocked" into a structured approval request:

1. A write/risky tool call with no grant -> `create()` a request, returned to the
   model as `approval_required` (with `approval_id`, risk_class, policy).
2. The HOST (human, via CLI/HTTP) calls `approve(approval_id)` out-of-band. The
   model cannot call this; reserved approval fields are stripped from MCP params.
3. A retry carrying the `approval_id` -> `consume()` succeeds ONLY if the host
   approved THAT id for THAT exact payload (digest bound), not expired, not used.

Grants are single-use, expire, and bind to a sha256 of (tool, args), so changing
the arguments after approval invalidates the grant.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4

from nexo.approval_tokens import matches_strict_token
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.redaction import redact_sensitive_text
from nexo.storage import write_private_text
from nexo.workspace_locks import WorkspaceLockManager

LOGGER = logging.getLogger(__name__)

_DEFAULT_TTL_SECONDS = 300.0
# NX-04: techo de aprobaciones pendientes en disco/memoria. Un modelo que spamea
# writes bloqueados generaria un archivo por intento; el cap acota el crecimiento
# y la fuga de metadatos. Se purga lo expirado antes de aplicar el tope.
MAX_PENDING_APPROVALS = 64


class McpApprovalBrokerError(RuntimeError):
    """El broker rechaza crear una aprobacion (fail-closed, p.ej. cap alcanzado)."""


# El MCP server corre en su propio proceso (stdio); el humano aprueba desde el
# REPL/HTTP de Nexo (otro proceso). Con approvals_dir, las requests se respaldan
# como JSON (SIN args crudos: solo digest + metadatos) bajo el data_dir del
# proyecto, y approve/consume cruzan procesos con el archivo como fuente de
# verdad de un solo uso (NX-04 / GAP-NEXO-008).
_APPROVAL_ID_RE = re.compile(r"^mcpappr_[0-9a-f]{12}$")


def payload_digest(tool: str, args: dict | None) -> str:
    canonical = json.dumps({"tool": tool, "args": args or {}}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def policy_state_for_context(
    scope: object = None,
    *,
    risk_policy: object = None,
    project_root: Path | None = None,
    degraded: bool = False,
) -> tuple[str, str]:
    """Devuelve ``(project_key, policy_generation)`` durable para ligar grants MCP."""

    if degraded:
        return ("degraded", "degraded")
    if scope is not None:
        conversation_id = str(getattr(scope, "conversation_id", "") or "")
        project_id = str(getattr(scope, "project_id", "") or "")
        primary = getattr(scope, "primary_working_directory", None)
        primary_str = str(primary) if primary is not None else ""
        additional = sorted(str(item) for item in (getattr(scope, "additional_working_directories", ()) or ()))
        raw_mode = getattr(scope, "permission_mode", "ask")
        mode_value = str(getattr(raw_mode, "value", raw_mode) or "ask")
        network = str(getattr(scope, "network_access", "off") or "off")
        generation = int(getattr(scope, "policy_generation", 1) or 1)
        project_key = f"conv:{conversation_id}|proj:{project_id}|root:{primary_str}"
        digest_source = json.dumps(
            {
                "cid": conversation_id,
                "project_id": project_id,
                "primary": primary_str,
                "additional": additional,
                "mode": mode_value,
                "network": network,
                "generation": generation,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()[:16]
        return (project_key, f"scope:{generation}:{mode_value}:{digest}")
    if risk_policy is not None or project_root is not None:
        root_str = str(getattr(risk_policy, "project_root", None) or project_root or "")
        profile_str = str(getattr(risk_policy, "risk_profile", "") or "")
        policies = dict(getattr(risk_policy, "class_policies", {}) or {})
        digest_source = json.dumps(
            {"root": root_str, "profile": profile_str, "policies": policies},
            sort_keys=True,
            ensure_ascii=False,
        )
        digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()[:16]
        return (f"root:{root_str}", f"risk:{profile_str or 'default'}:{digest}")
    return ("", "")


@dataclass
class McpApprovalRequest:
    approval_id: str
    tool: str
    payload_digest: str
    risk_class: str
    confirmation_policy: str
    created_at: float
    ttl_seconds: float = _DEFAULT_TTL_SECONDS
    approved: bool = False
    consumed: bool = False
    operation_token: str = ""
    strict_confirmed: bool = False
    project_key: str = ""
    policy_generation: str = ""

    @property
    def confirmation_token(self) -> str:
        return self.operation_token or f"mcp {redact_sensitive_text(self.tool, 160)}"

    def is_expired(self, now: float) -> bool:
        if not (math.isfinite(now) and math.isfinite(self.created_at) and math.isfinite(self.ttl_seconds)):
            return True
        return (now - self.created_at) >= self.ttl_seconds

    def to_dict(self) -> dict[str, object]:
        return {
            "approval_id": self.approval_id,
            "tool": self.tool,
            "risk_class": self.risk_class,
            "confirmation_policy": self.confirmation_policy,
            "approved": self.approved,
            "consumed": self.consumed,
        }


class McpApprovalBroker:
    """Thread-safe broker. The model never approves; the host does.

    Sin ``approvals_dir`` es in-process puro (comportamiento historico). Con
    ``approvals_dir``, cada request se respalda en un JSON con metadatos
    redactados (nunca los args crudos) para que un proceso host distinto pueda
    listar/aprobar/denegar, y el consumo de un grant aprobado-por-archivo exige
    reclamar el archivo (unlink) para mantener el un-solo-uso entre procesos.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        approvals_dir: Path | None = None,
        policy_state_provider: Callable[[], tuple[str, str]] | None = None,
    ) -> None:
        self._ttl = ttl_seconds
        self._requests: dict[str, McpApprovalRequest] = {}
        self._lock = threading.RLock()
        self._approvals_dir = Path(approvals_dir) if approvals_dir is not None else None
        self._policy_state_provider = policy_state_provider
        self._decision_locks = (
            WorkspaceLockManager(self._approvals_dir.parent / "mcp_approval_decisions.json", create_parent=False)
            if self._approvals_dir is not None
            else None
        )

    def _discover_policy_state(self) -> tuple[str, str] | None:
        if self._policy_state_provider is not None:
            return self._policy_state_provider()
        if self._approvals_dir is None:
            return None
        runtime_dir = self._approvals_dir.parent
        conv_dir = runtime_dir.parent
        convs_root = conv_dir.parent
        if runtime_dir.name == "runtime" and convs_root.name == "conversations":
            scope_file = conv_dir / "scope.json"
            if (
                is_link_or_reparse_point(convs_root)
                or is_link_or_reparse_point(conv_dir)
                or is_link_or_reparse_point(scope_file)
            ):
                return ("degraded", "degraded:unsafe")
            if not scope_file.is_file():
                return ("degraded", "degraded:missing")
            try:
                from nexo.conversation_scope import ConversationScopeStore

                scope = ConversationScopeStore(convs_root.parent).load(conv_dir.name)
                return policy_state_for_context(scope)
            except Exception:
                return ("degraded", "degraded:unreadable")
        return None

    def _invalidate_request(self, approval_id: str) -> None:
        self._requests.pop(approval_id, None)
        self._claim_file(approval_id)

    def _decision_guard(self) -> AbstractContextManager[None]:
        locks = self._decision_locks
        if locks is None or not locks.lock_file.parent.is_dir():
            return nullcontext()
        return locks.mutation_guard()

    # -- respaldo en archivo -------------------------------------------------

    def _request_path(self, approval_id: str) -> Path | None:
        if self._approvals_dir is None or not _APPROVAL_ID_RE.match(str(approval_id or "")):
            return None
        return self._approvals_dir / f"{approval_id}.json"

    def _persist(self, request: McpApprovalRequest) -> bool:
        path = self._request_path(request.approval_id)
        if path is None:
            return True
        payload = {
            "approval_id": request.approval_id,
            "tool": request.tool,
            "payload_digest": request.payload_digest,
            "risk_class": request.risk_class,
            "confirmation_policy": request.confirmation_policy,
            "created_at": request.created_at,
            "ttl_seconds": request.ttl_seconds,
            "approved": request.approved,
            "operation_token": request.operation_token,
            "strict_confirmed": request.strict_confirmed,
            "project_key": request.project_key,
            "policy_generation": request.policy_generation,
        }
        try:
            # NX-04: escritura atomica + owner-only (0o600) con dir 0o700. El flag
            # `approved` (integridad critica) vivia en JSON world-readable bajo el
            # data_dir; ahora queda al mismo nivel que credentials.py.
            write_private_text(path, json.dumps(payload, ensure_ascii=False))
        except OSError as exc:
            LOGGER.warning("No se pudo respaldar la approval MCP %s: %s", request.approval_id, exc)
            return False
        return True

    def _load_from_file(self, approval_id: str) -> McpApprovalRequest | None:
        path = self._request_path(approval_id)
        if path is None:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        try:
            policy = str(payload.get("confirmation_policy", ""))
            strict_confirmed = payload.get("strict_confirmed") is True
            return McpApprovalRequest(
                approval_id=str(payload["approval_id"]),
                tool=str(payload.get("tool", "")),
                payload_digest=str(payload.get("payload_digest", "")),
                risk_class=str(payload.get("risk_class", "")),
                confirmation_policy=policy,
                created_at=float(payload.get("created_at", 0.0)),
                ttl_seconds=float(payload.get("ttl_seconds", _DEFAULT_TTL_SECONDS)),
                approved=payload.get("approved") is True and (policy != "confirm_strict" or strict_confirmed),
                operation_token=str(payload.get("operation_token", "")),
                strict_confirmed=strict_confirmed,
                project_key=str(payload.get("project_key", "") or ""),
                policy_generation=str(payload.get("policy_generation", "") or ""),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _claim_file(self, approval_id: str) -> bool:
        """Elimina el archivo de la request: la primera eliminacion gana (un solo uso)."""
        path = self._request_path(approval_id)
        if path is None:
            return False
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            LOGGER.warning("No se pudo reclamar la approval MCP %s: %s", approval_id, exc)
            return False

    def purge_expired(self) -> int:
        """Borra del disco las requests expiradas (idempotente, fail-open).

        Solo purga las que cargan y estan expiradas; una entrada ilegible/torn se
        deja intacta (nunca se borra una posible aprobacion valida). Tambien poda
        las in-memory consumidas/expiradas. Nunca lanza: es limpieza oportunista.
        """
        now = time.time()
        removed = 0
        with self._lock:
            if self._approvals_dir is not None and self._approvals_dir.is_dir():
                for path in sorted(self._approvals_dir.glob("mcpappr_*.json")):
                    loaded = self._load_from_file(path.stem)
                    if loaded is not None and loaded.is_expired(now):
                        try:
                            path.unlink()
                            removed += 1
                        except FileNotFoundError:
                            continue
                        except OSError as exc:
                            LOGGER.warning("No se pudo purgar la approval MCP %s: %s", path.stem, exc)
            stale = [aid for aid, req in self._requests.items() if req.consumed or req.is_expired(now)]
            for aid in stale:
                self._requests.pop(aid, None)
        return removed

    def _live_pending_count(self, now: float) -> int:
        """Aprobaciones vivas (no consumidas ni expiradas), memoria + disco sin doble conteo."""
        seen = set(self._requests)
        count = sum(1 for req in self._requests.values() if not req.consumed and not req.is_expired(now))
        if self._approvals_dir is not None and self._approvals_dir.is_dir():
            for path in self._approvals_dir.glob("mcpappr_*.json"):
                if path.stem in seen:
                    continue
                loaded = self._load_from_file(path.stem)
                if loaded is not None and not loaded.consumed and not loaded.is_expired(now):
                    count += 1
        return count

    # -- API host ------------------------------------------------------------

    def create(
        self,
        tool: str,
        args: dict | None,
        risk_class: str,
        confirmation_policy: str,
        *,
        operation_token: str = "",
        project_key: str | None = None,
        policy_generation: str | None = None,
    ) -> McpApprovalRequest:
        if operation_token and redact_sensitive_text(operation_token, 200) != operation_token:
            raise McpApprovalBrokerError(
                "La confirmacion MCP contiene un token que no se puede presentar con seguridad"
            )
        discovered = self._discover_policy_state()
        bound_project = project_key if project_key is not None else (discovered[0] if discovered is not None else "")
        bound_generation = (
            policy_generation if policy_generation is not None else (discovered[1] if discovered is not None else "")
        )
        with self._lock:
            # Purga oportunista + cap fail-closed: acota el crecimiento en disco
            # ante un modelo que spamea writes bloqueados.
            self.purge_expired()
            if self._live_pending_count(time.time()) >= MAX_PENDING_APPROVALS:
                raise McpApprovalBrokerError(
                    f"limite de aprobaciones pendientes alcanzado ({MAX_PENDING_APPROVALS}); "
                    "resuelve o espera a que expiren las existentes"
                )
            request = McpApprovalRequest(
                approval_id=f"mcpappr_{uuid4().hex[:12]}",
                tool=tool,
                payload_digest=payload_digest(tool, args),
                risk_class=risk_class,
                confirmation_policy=confirmation_policy,
                created_at=time.time(),
                ttl_seconds=self._ttl,
                operation_token=operation_token,
                project_key=bound_project,
                policy_generation=bound_generation,
            )
            if not self._persist(request):
                raise McpApprovalBrokerError("No se pudo guardar la aprobacion MCP")
            self._requests[request.approval_id] = request
            return request

    def get(self, approval_id: str) -> McpApprovalRequest | None:
        with self._lock:
            found = self._requests.get(approval_id)
            if found is None:
                return self._load_from_file(approval_id)
            if self._approvals_dir is not None and not found.consumed:
                file_request = self._load_from_file(approval_id)
                if file_request is None:
                    # Respaldo eliminado en disco por deny(), purge_expired() o consumo remoto.
                    self._requests.pop(approval_id, None)
                    return None
                if (
                    file_request.payload_digest == found.payload_digest
                    and file_request.confirmation_policy == found.confirmation_policy
                    and file_request.operation_token == found.operation_token
                ):
                    found.approved = file_request.approved
                    found.strict_confirmed = file_request.strict_confirmed
                else:
                    return None
            return found

    def pending(self) -> list[dict[str, object]]:
        self.purge_expired()
        now = time.time()
        with self._lock:
            merged: dict[str, McpApprovalRequest] = {}
            if self._approvals_dir is not None and self._approvals_dir.is_dir():
                for path in sorted(self._approvals_dir.glob("mcpappr_*.json")):
                    loaded = self._load_from_file(path.stem)
                    if loaded is not None:
                        merged[loaded.approval_id] = loaded
            for aid, req in list(self._requests.items()):
                if self._approvals_dir is None:
                    merged[aid] = req
                    continue
                disk_req = merged.get(aid)
                if disk_req is None:
                    if not req.consumed:
                        self._requests.pop(aid, None)
                    continue
                if disk_req.payload_digest == req.payload_digest and not req.consumed:
                    req.approved = disk_req.approved
                    req.strict_confirmed = disk_req.strict_confirmed
                    merged[aid] = req
                elif req.consumed:
                    merged[aid] = req
            return [req.to_dict() for req in merged.values() if not req.consumed and not req.is_expired(now)]

    def pending_snapshot(self) -> tuple[Mapping[str, object], ...]:
        """Lectura inmutable sin purge_expired ni escrituras al respaldo."""
        now = time.time()
        with self._lock:
            if self._approvals_dir is None:
                merged = dict(self._requests)
            else:
                merged = {}
                if self._approvals_dir.is_dir():
                    for path in sorted(self._approvals_dir.glob("mcpappr_*.json")):
                        loaded = self._load_from_file(path.stem)
                        if loaded is None:
                            if path.exists():
                                raise ValueError("No se pudo leer una aprobacion MCP")
                            continue
                        in_mem = self._requests.get(loaded.approval_id)
                        if in_mem is not None and in_mem.consumed:
                            merged[loaded.approval_id] = in_mem
                        else:
                            merged[loaded.approval_id] = loaded
            return tuple(
                MappingProxyType({**req.to_dict(), "created_at": req.created_at})
                for req in merged.values()
                if not req.approved and not req.consumed and not req.is_expired(now)
            )

    def approve(self, approval_id: str, *, confirmation_token: str = "") -> bool:
        """Host-only. Marks a pending request as approved. Never called by the model."""
        with self._lock, self._decision_guard():
            request = self.get(approval_id)
            if request is None or request.consumed or request.is_expired(time.time()):
                return False
            live_state = self._discover_policy_state()
            if live_state is not None and (
                request.project_key != live_state[0] or request.policy_generation != live_state[1]
            ):
                self._invalidate_request(approval_id)
                return False
            if request.confirmation_policy == "confirm_strict":
                if not matches_strict_token(confirmation_token, request.confirmation_token):
                    return False
            if request.approved:
                return True
            request.strict_confirmed = request.confirmation_policy == "confirm_strict"
            request.approved = True
            if self._persist(request):
                return True
            request.approved = request.strict_confirmed = False
            return False

    def deny(self, approval_id: str) -> bool:
        with self._lock, self._decision_guard():
            in_memory = self._requests.pop(approval_id, None) is not None
            on_disk = self._claim_file(approval_id)
            return in_memory or on_disk

    def consume_checked(
        self,
        approval_id: str,
        tool: str,
        args: dict | None,
        *,
        require_strict: bool = False,
        operation_token: str = "",
        expected_project_key: str | None = None,
        expected_policy_generation: str | None = None,
    ) -> tuple[bool, str]:
        """Consume un grant de un solo uso y devuelve ``(ok, motivo)``."""
        with self._lock, self._decision_guard():
            request = self.get(approval_id)
            if request is None or request.consumed:
                return False, "not_found_or_consumed"
            if request.is_expired(time.time()):
                return False, "expired"
            if expected_project_key is not None or expected_policy_generation is not None:
                if request.project_key != (expected_project_key or ""):
                    self._invalidate_request(approval_id)
                    return False, "project_mismatch"
                if request.policy_generation != (expected_policy_generation or ""):
                    self._invalidate_request(approval_id)
                    return False, "stale_policy_generation"
            live_state = self._discover_policy_state()
            if live_state is not None:
                if request.project_key != live_state[0]:
                    self._invalidate_request(approval_id)
                    return False, "project_mismatch"
                if request.policy_generation != live_state[1]:
                    self._invalidate_request(approval_id)
                    return False, "stale_policy_generation"
            if request.tool != tool or request.payload_digest != payload_digest(tool, args):
                return False, "payload_mismatch"
            if not request.approved:
                return False, "not_approved"
            if (require_strict or request.confirmation_policy == "confirm_strict") and (
                not request.strict_confirmed
                or request.confirmation_policy != "confirm_strict"
                or request.operation_token != operation_token
            ):
                return False, "strict_confirmation_required"
            if self._approvals_dir is not None and not self._claim_file(approval_id):
                # Otro proceso consumio primero: un solo uso entre procesos.
                return False, "already_claimed"
            request.consumed = True
            self._requests[approval_id] = request
            return True, "ok"

    def consume(
        self,
        approval_id: str,
        tool: str,
        args: dict | None,
        *,
        require_strict: bool = False,
        operation_token: str = "",
        expected_project_key: str | None = None,
        expected_policy_generation: str | None = None,
    ) -> bool:
        """True only if approved-by-host + digest matches + not expired + not used.

        Single-use. The model cannot satisfy this without the host having approved
        THIS approval_id for THIS exact (tool, args) payload."""
        ok, _ = self.consume_checked(
            approval_id,
            tool,
            args,
            require_strict=require_strict,
            operation_token=operation_token,
            expected_project_key=expected_project_key,
            expected_policy_generation=expected_policy_generation,
        )
        return ok
