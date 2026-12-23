"""Correlacion de trazas de 6 eslabones y exportacion OTel opt-in bajo I4 (I9.3)."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.data_paths import workspace_data_dir
from nexo.redaction import redact_known_secrets, redact_sensitive_text
from nexo.telemetry import authorize_telemetry_egress

TRACE_SCHEMA_VERSION = "nexo.trace/1"
OTEL_SEMCONV_REVISION = "1.27.0"
TRACE_LINK_KINDS: tuple[str, ...] = ("turn", "child", "tool", "provider", "cost", "verification")

_FALSE_VALUES = frozenset({"", "0", "false", "no", "off", "disabled"})
_ALLOWED_ATTRIBUTE_KEYS = frozenset(
    {
        "conversation_id",
        "turn_id",
        "child_id",
        "thread_id",
        "tool_name",
        "provider",
        "model",
        "alias",
        "prompt_tokens",
        "output_tokens",
        "estimated_cost_usd",
        "verification_status",
        "status",
        "duration_ms",
        "error_code",
        "otel.semconv.version",
    }
)


def trace_export_enabled() -> bool:
    return os.environ.get("NEXO_TRACE_EXPORT_ENABLED", "0").strip().lower() not in _FALSE_VALUES


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def _now_ns() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1_000_000_000)


def _sanitize_attributes(raw: Mapping[str, object] | None) -> dict[str, object]:
    """Aplica allowlist estricta y redaccion; excluye contenidos, argumentos, resultados y baggage."""
    clean: dict[str, object] = {"otel.semconv.version": OTEL_SEMCONV_REVISION}
    if not raw:
        return clean
    for key, value in raw.items():
        k = str(key).strip()
        if k not in _ALLOWED_ATTRIBUTE_KEYS:
            continue
        if isinstance(value, bool):
            clean[k] = value
        elif isinstance(value, (int, float)):
            clean[k] = value
        elif value is not None:
            clean[k] = redact_known_secrets(redact_sensitive_text(str(value), 160), 160)
    return clean


@dataclass(frozen=True)
class TraceContext:
    """Contexto W3C/Nexo que viaja entre turnos, hilos hijos y ejecutor de tareas."""

    trace_id: str
    span_id: str
    parent_span_id: str = ""
    conversation_id: str = ""
    turn_id: str = ""
    child_id: str = ""

    @classmethod
    def root(cls, *, conversation_id: str = "", turn_id: str = "") -> TraceContext:
        return cls(
            trace_id=new_trace_id(),
            span_id=new_span_id(),
            parent_span_id="",
            conversation_id=conversation_id,
            turn_id=turn_id,
        )

    def child(self, *, child_id: str = "", conversation_id: str = "") -> TraceContext:
        return TraceContext(
            trace_id=self.trace_id,
            span_id=new_span_id(),
            parent_span_id=self.span_id,
            conversation_id=conversation_id or self.conversation_id,
            turn_id=self.turn_id,
            child_id=child_id or self.child_id,
        )

    def to_w3c_traceparent(self) -> str:
        # Solo propagamos traceparent; nunca incluimos tracestate/baggage arbitrario.
        return f"00-{self.trace_id}-{self.span_id}-01"

    def to_dict(self) -> dict[str, str]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "conversation_id": self.conversation_id,
            "turn_id": self.turn_id,
            "child_id": self.child_id,
        }


@dataclass(frozen=True)
class CorrelatedSpan:
    link_kind: str
    name: str
    trace_id: str
    span_id: str
    parent_span_id: str
    status: str
    start_time_unix_nano: int
    end_time_unix_nano: int
    attributes: dict[str, object] = field(default_factory=dict)

    def to_otel_dict(self) -> dict[str, object]:
        return {
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id,
            "name": self.name,
            "linkKind": self.link_kind,
            "startTimeUnixNano": str(self.start_time_unix_nano),
            "endTimeUnixNano": str(self.end_time_unix_nano),
            "status": {"code": "OK" if self.status == "ok" else "ERROR", "message": self.status},
            "attributes": dict(self.attributes),
        }


class CorrelatedTraceRecorder:
    """Registra y correlaciona localmente los 6 eslabones de ejecucion sin egreso implicito."""

    def __init__(self, *, trace_id: str | None = None, export_enabled: bool | None = None) -> None:
        self.trace_id = trace_id or new_trace_id()
        self.export_enabled = trace_export_enabled() if export_enabled is None else bool(export_enabled)
        self._spans: list[CorrelatedSpan] = []

    def record_link(
        self,
        link_kind: str,
        *,
        name: str = "",
        span_id: str | None = None,
        parent_span_id: str = "",
        status: str = "ok",
        duration_ms: int = 0,
        attributes: Mapping[str, object] | None = None,
    ) -> CorrelatedSpan:
        if link_kind not in TRACE_LINK_KINDS:
            raise ValueError(f"Eslabon de traza invalido: {link_kind!r}")
        end_ns = _now_ns()
        start_ns = max(0, end_ns - max(0, int(duration_ms)) * 1_000_000)
        safe_status = redact_known_secrets(redact_sensitive_text(str(status or "ok"), 80), 80)
        attrs = _sanitize_attributes(attributes)
        attrs["duration_ms"] = max(0, int(duration_ms))
        span = CorrelatedSpan(
            link_kind=link_kind,
            name=name or f"nexo.{link_kind}",
            trace_id=self.trace_id,
            span_id=span_id or new_span_id(),
            parent_span_id=parent_span_id,
            status=safe_status,
            start_time_unix_nano=start_ns,
            end_time_unix_nano=end_ns,
            attributes=attrs,
        )
        self._spans.append(span)
        return span

    def spans(self) -> tuple[CorrelatedSpan, ...]:
        return tuple(self._spans)

    def covered_links(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(span.link_kind for span in self._spans))

    def to_otel_payload(self) -> dict[str, object]:
        return {
            "schema": TRACE_SCHEMA_VERSION,
            "otel_semconv_version": OTEL_SEMCONV_REVISION,
            "trace_id": self.trace_id,
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": {
                            "service.name": "nexo",
                            "otel.semconv.version": OTEL_SEMCONV_REVISION,
                        }
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "nexo.harness", "version": OTEL_SEMCONV_REVISION},
                            "spans": [span.to_otel_dict() for span in self._spans],
                        }
                    ],
                }
            ],
        }

    def export_local_jsonl(self, workspace_path: Path) -> Path | None:
        if not self.export_enabled:
            return None
        target_dir = workspace_data_dir(workspace_path.resolve()) / "diagnostics"
        if target_dir.exists() and is_link_or_reparse_point(target_dir):
            return None
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / "traces.jsonl"
        if out_path.exists() and is_link_or_reparse_point(out_path):
            return None
        import json

        with out_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(self.to_otel_payload(), ensure_ascii=False) + "\n")
        return out_path

    def export_remote(
        self,
        *,
        destination: str,
        grant: object | None,
        sender: Callable[[str, dict[str, object], Mapping[str, str]], Any] | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        parent_context: TraceContext | None = None,
    ) -> dict[str, object]:
        if not self.export_enabled:
            raise PermissionError("Exportador de trazas deshabilitado por defecto (opt-in requerido).")
        authorize_telemetry_egress(
            destination=destination,
            grant=grant,
            session_id=session_id,
            project_id=project_id,
            consume=True,
        )
        payload = self.to_otel_payload()
        headers = {"Content-Type": "application/json"}
        if parent_context is not None:
            headers["traceparent"] = parent_context.to_w3c_traceparent()
        if sender is not None:
            sender(destination, payload, headers)
        return payload
