from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore

LOGGER = logging.getLogger(__name__)

AUTHORITATIVE_TOOL_STATUSES = {"ok", "success", "completed"}
ERROR_TOOL_STATUSES = {"blocked", "failed", "error", "skipped"}

# Herramientas cuyo "ok"/autorizacion operativa depende del OUTCOME de
# validacion (pass), no solo de que el proceso haya terminado. Un resultado
# fallido no autoriza claims aunque una capa legacy conserve execution_status.
TEST_EXECUTION_TOOLS = {"run_tests"}
# Un outcome que demuestra que los tests REALMENTE corrieron (aunque fallaran).
RAN_TEST_OUTCOMES = {"pass", "fail", "skipped"}
CLAIM_PATH_RE = re.compile(
    r"(?P<path>(?:[A-Za-z]:[/\\])?[A-Za-z0-9_./\\:-]+\.(?:py|js|jsx|ts|tsx|json|md|toml|ya?ml|txt|ini|cfg|html|css|sql|go|java|rs|env))",
    re.IGNORECASE,
)


def _duration_ms(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**9 else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class ToolEvidenceRecord:
    evidence_id: str
    tool_name: str
    action_type: str
    source: str
    workspace: str
    ok: bool
    status: str
    sanitized_input: dict[str, object] = field(default_factory=dict)
    affected_path: str = ""
    chars_read: int = 0
    command: str = ""
    output_excerpt: str = ""
    error: str = ""
    job_id: str = ""
    mission_id: str = ""
    timestamp: str = field(default_factory=_now)
    authorizes_operational_claim: bool = False
    # Outcome de validacion (solo herramientas de test): pass|fail|skipped|
    # unknown. Vacio para herramientas no-test. Separa "el comando termino"
    # (status/execution) de "la validacion paso" (outcome).
    outcome: str = ""
    duration_ms: int | None = None
    action_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "evidence_id": self.evidence_id,
            "tool_name": self.tool_name,
            "action_type": self.action_type,
            "source": self.source,
            "workspace": self.workspace,
            "ok": self.ok,
            "status": self.status,
            "sanitized_input": self.sanitized_input,
            "affected_path": self.affected_path,
            "chars_read": self.chars_read,
            "command": self.command,
            "output_excerpt": self.output_excerpt,
            "error": self.error,
            "job_id": self.job_id,
            "mission_id": self.mission_id,
            "timestamp": self.timestamp,
            "authorizes_operational_claim": self.authorizes_operational_claim,
            "outcome": self.outcome,
            "duration_ms": self.duration_ms,
            "action_id": self.action_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> ToolEvidenceRecord:
        return cls(
            evidence_id=str(payload.get("evidence_id", "")) or f"evi_{uuid4().hex[:12]}",
            tool_name=str(payload.get("tool_name", "")),
            action_type=str(payload.get("action_type", "")),
            source=str(payload.get("source", "")),
            workspace=str(payload.get("workspace", "")),
            ok=bool(payload.get("ok", False)),
            status=str(payload.get("status", "")),
            sanitized_input=dict(
                payload.get("sanitized_input", {}) if isinstance(payload.get("sanitized_input"), dict) else {}
            ),
            affected_path=str(payload.get("affected_path", "")),
            chars_read=_safe_int(payload.get("chars_read", 0)),
            command=str(payload.get("command", "")),
            output_excerpt=str(payload.get("output_excerpt", "")),
            error=str(payload.get("error", "")),
            job_id=str(payload.get("job_id", "")),
            mission_id=str(payload.get("mission_id", "")),
            timestamp=str(payload.get("timestamp", "")) or _now(),
            authorizes_operational_claim=bool(payload.get("authorizes_operational_claim", False)),
            outcome=str(payload.get("outcome", "")),
            duration_ms=_duration_ms(payload.get("duration_ms")),
            action_id=str(payload.get("action_id", "")),
        )


@dataclass(frozen=True)
class ToolEvidenceSummary:
    registered_tools: tuple[str, ...] = ()
    used_tools: tuple[str, ...] = ()
    missing_tools: tuple[str, ...] = ()
    last_success: ToolEvidenceRecord | None = None
    last_failure: ToolEvidenceRecord | None = None
    last_response_evidence_ok: bool | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "registered_tools": list(self.registered_tools),
            "used_tools": list(self.used_tools),
            "missing_tools": list(self.missing_tools),
            "last_success": self.last_success.to_dict() if self.last_success else None,
            "last_failure": self.last_failure.to_dict() if self.last_failure else None,
            "last_response_evidence_ok": self.last_response_evidence_ok,
        }


class ToolEvidenceLedger:
    """Append-only operational evidence for real tool/action executions."""

    def __init__(self, file_path: Path, *, event_bus=None) -> None:
        self.file_path = file_path
        self.store = JsonlStore(file_path)
        self.event_bus = event_bus

    @classmethod
    def for_data_dir(cls, data_dir: Path, *, event_bus=None) -> ToolEvidenceLedger:
        return cls(data_dir / "artifacts" / "tool_evidence.jsonl", event_bus=event_bus)

    def attach_event_bus(self, event_bus) -> None:
        self.event_bus = event_bus

    def record_tool_result(
        self,
        *,
        tool_name: str,
        action_type: str = "",
        input_payload: dict[str, object] | None = None,
        result=None,
        status: str = "",
        ok: bool | None = None,
        output: object = "",
        error: object = "",
        artifacts: dict[str, object] | None = None,
        workspace: Path | str = "",
        source: str = "",
        job_id: str = "",
        mission_id: str = "",
        outcome: str = "",
        duration_ms: int | None = None,
        action_id: str = "",
    ) -> ToolEvidenceRecord:
        artifacts = dict(artifacts or _artifacts_from_result(result))
        status = status or str(getattr(result, "status", "") or "")
        resolved_status = status
        resolved_ok = bool(ok) if ok is not None else status in AUTHORITATIVE_TOOL_STATUSES
        # Herramientas de test: el "ok" operativo y la autorizacion de claims
        # dependen del OUTCOME de validacion, NO de que el proceso terminara.
        # P0-2: un test fallido (returncode!=0) NUNCA debe autorizar "tests
        # pasaron", aunque la accion se marcara como 'completed'.
        resolved_outcome = _resolve_test_outcome(tool_name, outcome, artifacts)
        if tool_name in TEST_EXECUTION_TOOLS:
            resolved_ok = resolved_outcome == "pass"
        if artifacts.get("returncode") is not None:
            try:
                returncode = int(str(artifacts["returncode"]).strip())
            except (TypeError, ValueError):
                resolved_ok = False
                resolved_status = "failed"
            else:
                if returncode != 0:
                    resolved_ok = False
                    resolved_status = "failed"
        output_text = output if output != "" else getattr(result, "output", "")
        error_text = error if error != "" else (getattr(result, "error", "") or getattr(result, "blocked_reason", ""))
        record = ToolEvidenceRecord(
            evidence_id=f"evi_{uuid4().hex[:12]}",
            tool_name=tool_name,
            action_type=action_type or tool_name,
            source=source or "unknown",
            workspace=str(workspace or ""),
            ok=resolved_ok,
            status=resolved_status or ("ok" if resolved_ok else "failed"),
            sanitized_input=_sanitize_payload(input_payload or {}),
            affected_path=_extract_path(artifacts),
            chars_read=_safe_int(artifacts.get("chars") or artifacts.get("chars_read") or 0),
            command=redact_sensitive_text(artifacts.get("command", ""), 600),
            output_excerpt=redact_sensitive_text(output_text, 900),
            error=redact_sensitive_text(error_text, 600),
            job_id=job_id,
            mission_id=mission_id,
            authorizes_operational_claim=resolved_ok and _tool_authorizes_claim(tool_name),
            outcome=resolved_outcome,
            duration_ms=_duration_ms(duration_ms),
            action_id=action_id,
        )
        self.store.append(record.to_dict())
        self._emit_event(record)
        return record

    def record_response_guard(
        self,
        *,
        ok: bool,
        missing_claims: Iterable[str] = (),
        workspace: Path | str = "",
        source: str = "response_cycle",
        job_id: str = "",
        mission_id: str = "",
    ) -> ToolEvidenceRecord:
        return self.record_tool_result(
            tool_name="response_guard",
            action_type="claim_guard",
            input_payload={"missing_claims": list(missing_claims)},
            status="ok" if ok else "blocked",
            ok=ok,
            artifacts={"path": ""},
            workspace=workspace,
            source=source,
            job_id=job_id,
            mission_id=mission_id,
            output="operational_claims_ok" if ok else "operational_claims_blocked",
            error="" if ok else "; ".join(str(item) for item in missing_claims),
        )

    def recent(self, *, limit: int = 50, job_id: str = "", mission_id: str = "") -> tuple[ToolEvidenceRecord, ...]:
        rows = [ToolEvidenceRecord.from_dict(row) for row in self.store.read_all() if row.get("tool_name")]
        if job_id:
            rows = [row for row in rows if row.job_id == job_id]
        if mission_id:
            rows = [row for row in rows if row.mission_id == mission_id]
        return tuple(rows[-max(1, int(limit or 1)) :])

    def find_action_record(self, job_id: str, action_id: str) -> ToolEvidenceRecord | None:
        """Ultimo registro de ``action_id`` en ``job_id`` (reconciliacion tras un corte)."""
        if not job_id or not action_id:
            return None
        for row in reversed(self.store.read_all()):
            if row.get("job_id") == job_id and row.get("action_id") == action_id and row.get("tool_name"):
                return ToolEvidenceRecord.from_dict(row)
        return None

    def summarize(
        self,
        *,
        registered_tools: Iterable[str] = (),
        required_tools: Iterable[str] = (),
        job_id: str = "",
        mission_id: str = "",
        limit: int = 80,
    ) -> ToolEvidenceSummary:
        records = self.recent(limit=limit, job_id=job_id, mission_id=mission_id)
        used = tuple(dict.fromkeys(record.tool_name for record in records if record.tool_name != "response_guard"))
        required = tuple(dict.fromkeys(str(item) for item in required_tools if str(item)))
        missing = tuple(tool for tool in required if tool not in used)
        successes = [record for record in records if record.ok and record.tool_name != "response_guard"]
        failures = [record for record in records if not record.ok and record.tool_name != "response_guard"]
        guard_records = [record for record in records if record.tool_name == "response_guard"]
        return ToolEvidenceSummary(
            registered_tools=tuple(dict.fromkeys(str(item) for item in registered_tools if str(item))),
            used_tools=used,
            missing_tools=missing,
            last_success=successes[-1] if successes else None,
            last_failure=failures[-1] if failures else None,
            last_response_evidence_ok=guard_records[-1].ok if guard_records else None,
        )

    def has_authorized_evidence(
        self,
        required_tools: Iterable[str],
        *,
        job_id: str = "",
        mission_id: str = "",
        limit: int = 80,
    ) -> bool:
        required = {str(item) for item in required_tools if str(item)}
        if not required:
            return True
        for record in self.recent(limit=limit, job_id=job_id, mission_id=mission_id):
            if record.tool_name in required and record.authorizes_operational_claim:
                return True
        return False

    def has_test_execution_evidence(
        self,
        *,
        job_id: str = "",
        mission_id: str = "",
        limit: int = 80,
    ) -> bool:
        """True si hay evidencia de que los tests REALMENTE corrieron.

        Distinto de has_authorized_evidence(["run_tests"]): aqui basta con que
        el proceso de tests se ejecutara (pass/fail/skipped). Sostiene el claim
        "ejecute tests", pero NO el claim "los tests pasaron".
        """
        for record in self.recent(limit=limit, job_id=job_id, mission_id=mission_id):
            if record.tool_name in TEST_EXECUTION_TOOLS and record.outcome in RAN_TEST_OUTCOMES:
                return True
        return False

    def _emit_event(self, record: ToolEvidenceRecord) -> None:
        if self.event_bus is None:
            return
        try:
            from nexo.event_bus import AgentEvent

            self.event_bus.emit(
                AgentEvent(
                    event_type="tool_evidence_recorded",
                    source=record.source,
                    job_id=record.job_id,
                    payload={
                        "evidence_id": record.evidence_id,
                        "tool_name": record.tool_name,
                        "status": record.status,
                        "ok": record.ok,
                        "path": record.affected_path,
                        "mission_id": record.mission_id,
                    },
                    severity="info" if record.ok else "warning",
                    ephemeral_payload={"evidence": record.to_dict()},
                )
            )
        except Exception as exc:
            # Solo el tipo en WARNING: el texto de la excepcion podria arrastrar contenido.
            LOGGER.warning("No se pudo registrar evidencia de herramienta (%s)", type(exc).__name__)
            LOGGER.debug("Detalle del fallo de evidencia de herramienta", exc_info=True)
            return


@dataclass(frozen=True)
class OperationalClaimDecision:
    allowed: bool
    missing_claims: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    response: str = ""


class OperationalClaimGuard:
    """Enforces: no evidence, no operational claim."""

    # Cada regla: (nombre, herramientas, patrones, kind). `kind` selecciona la
    # comprobacion de evidencia:
    #   - "authorized": has_authorized_evidence(tools)
    #   - "test_execution": el comando de tests CORRIO (pass/fail/skipped)
    #   - "test_pass": los tests PASARON (outcome=pass, evidencia autorizada)
    CLAIM_RULES: tuple[tuple[str, tuple[str, ...], tuple[re.Pattern[str], ...], str], ...] = (
        (
            "lectura/analisis de archivos",
            ("read_file", "read_many_files", "retrieve_context", "search_repo", "inspect_project"),
            (
                re.compile(
                    r"\b(le[ií]|lei|he le[ií]do|revise|revis[eé]|he revisado|analic[eé]|he analizado|inspeccion[eé]|he inspeccionado)\b",
                    re.I,
                ),
                re.compile(
                    r"\b(abr[ií]|he abierto|localic[eé]|he localizado|vi|he visto|comprob[eé]|he comprobado)\b",
                    re.I,
                ),
            ),
            "authorized",
        ),
        (
            "busqueda en el repo",
            ("search_repo", "retrieve_context"),
            (re.compile(r"\b(busqu[eé]|he buscado|busque|search(?:ed)?|recuper[eé] contexto)\b", re.I),),
            "authorized",
        ),
        (
            "ejecucion de tests/comandos",
            ("run_tests", "run_read_only_command"),
            (
                re.compile(
                    r"\b(ejecut[eé]|he ejecutado|se ejecut[oó]|corr[ií] tests|se corr[ií] tests|run tests)\b",
                    re.I,
                ),
            ),
            "test_execution",
        ),
        (
            "salida de comandos",
            ("run_tests", "run_read_only_command"),
            (
                # "La salida del comando `ls /` es:" (la linea termina introduciendo la salida): sin comando ejecutado
                # con exito la salida es inventada. Explicar que suele imprimir un comando no termina en dos puntos.
                re.compile(
                    r"\b(?:salida|resultado|output)\s+(?:real\s+)?(?:del|de\s+la)\s+(?:comando|ejecuci[oó]n)\b[^\n]*:\s*$",
                    re.I,
                ),
                re.compile(r"\bcomando\s+`[^`\n]+`\s+(?:devolvi[oó]|retorn[oó]|imprimi[oó]|mostr[oó]|produjo)\b", re.I),
            ),
            "test_execution",
        ),
        (
            "resultado de tests (pasaron)",
            ("run_tests",),
            (
                re.compile(
                    r"\b(tests? pasaron|pruebas pasaron|valid[eé] con tests)\b",
                    re.I,
                ),
                re.compile(
                    r"\b(resultado|validaci[oó]n|verificaci[oó]n)(?:\s+final)?\s*:\s*(passed|pass|ok|exitosa|positivo)\b",
                    re.I,
                ),
                re.compile(
                    r"\b(verificaci[oó]n final ok|sin errores encontrados|all checks passed|all .* checks passed)\b",
                    re.I,
                ),
            ),
            "test_pass",
        ),
        (
            "cambios aplicados al filesystem",
            ("apply_patch",),
            (
                re.compile(
                    r"\b(modifiqu[eé]|he modificado|apliqu[eé]|he aplicado|cree el archivo|cre[eé] el archivo|actualic[eé]|he actualizado)\b",
                    re.I,
                ),
            ),
            "authorized",
        ),
        (
            "listado/inspeccion de workspace",
            ("list_dir", "inspect_project"),
            (re.compile(r"\b(list[eé]|he listado|inspeccion[eé] el workspace|explor[eé] el workspace)\b", re.I),),
            "authorized",
        ),
    )
    NEGATION_RE = re.compile(
        r"\b(no pude|no se pudo|sin evidencia|no tengo evidencia|no hay evidencia|no afirmo)\b", re.I
    )
    # Formas en -e sin acento que coinciden con el subjuntivo o el imperativo ("se evita que se ejecute", "para que se
    # revise"): solo cuentan como afirmacion fuera de una clausula subordinada. Las acentuadas (ejecuté) y los
    # participios (he ejecutado) no son ambiguas y siempre cuentan.
    AMBIGUOUS_FORM_RE = re.compile(
        r"(?:ejecut|revis|analic|inspeccion|localic|comprueb|busqu|apliqu|actualic|modifiqu|list|explor)e", re.I
    )
    SUBORDINATE_CUE_RE = re.compile(
        r"\b(?:si|que|cuando|para que|sin que|a menos que|antes de que|hasta que|evita(?:r)?|conviene|importante|"
        r"necesario|debe(?:r[ií]a)?|puede que|ojal[aá])\b",
        re.I,
    )

    @classmethod
    def _claims_in(cls, line: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
        """True si la linea contiene una afirmacion operativa real (no un subjuntivo de explicacion)."""
        for pattern in patterns:
            for match in pattern.finditer(line):
                words = match.group(0).split()
                if words and cls.AMBIGUOUS_FORM_RE.fullmatch(words[-1]):
                    sentence_prefix = re.split(r"[.!?]\s*", line[: match.start()])[-1]
                    if cls.SUBORDINATE_CUE_RE.search(sentence_prefix):
                        continue
                return True
        return False

    def validate(
        self,
        response: str,
        ledger: ToolEvidenceLedger | None,
        *,
        job_id: str = "",
        mission_id: str = "",
    ) -> OperationalClaimDecision:
        missing: list[str] = []
        required_tools: list[str] = []
        if not response.strip():
            return OperationalClaimDecision(True, response=response)
        lines = response.splitlines() or [response]
        for claim_name, tools, patterns, kind in self.CLAIM_RULES:
            matched_lines = tuple(
                line for line in lines if not self.NEGATION_RE.search(line) and self._claims_in(line, patterns)
            )
            if not matched_lines:
                continue
            required_tools.extend(tools)
            if not self._has_evidence_for_kind(ledger, kind, tools, job_id=job_id, mission_id=mission_id):
                missing.append(f"{claim_name} requiere evidencia de: {', '.join(tools)}")
                continue
            missing_paths = self._missing_claim_paths(
                matched_lines,
                ledger,
                tools,
                job_id=job_id,
                mission_id=mission_id,
            )
            if missing_paths:
                missing.append(f"{claim_name} cita ruta(s) sin evidencia especifica: {', '.join(missing_paths)}")
        if not missing:
            return OperationalClaimDecision(
                True, required_tools=tuple(dict.fromkeys(required_tools)), response=response
            )
        guarded = self._strip_unsupported_claim_lines(response, missing)
        return OperationalClaimDecision(
            False,
            missing_claims=tuple(dict.fromkeys(missing)),
            required_tools=tuple(dict.fromkeys(required_tools)),
            response=guarded,
        )

    @staticmethod
    def _has_evidence_for_kind(
        ledger: ToolEvidenceLedger | None,
        kind: str,
        tools: tuple[str, ...],
        *,
        job_id: str,
        mission_id: str,
    ) -> bool:
        if ledger is None:
            return False
        if kind == "test_execution":
            # "Ejecute tests/comandos": basta con que corrieran (pass/fail) o con
            # evidencia autorizada de un comando read-only.
            if ledger.has_test_execution_evidence(job_id=job_id, mission_id=mission_id):
                return True
            return ledger.has_authorized_evidence(["run_read_only_command"], job_id=job_id, mission_id=mission_id)
        if kind == "test_pass":
            # "Los tests pasaron": exige outcome=pass (evidencia autorizada).
            return ledger.has_authorized_evidence(["run_tests"], job_id=job_id, mission_id=mission_id)
        return ledger.has_authorized_evidence(tools, job_id=job_id, mission_id=mission_id)

    @staticmethod
    def _missing_claim_paths(
        lines: tuple[str, ...],
        ledger: ToolEvidenceLedger | None,
        tools: tuple[str, ...],
        *,
        job_id: str,
        mission_id: str,
    ) -> tuple[str, ...]:
        claimed = tuple(dict.fromkeys(_extract_claim_paths("\n".join(lines))))
        if not claimed or ledger is None:
            return ()
        evidence_paths = _authorized_evidence_paths(
            ledger,
            tools,
            job_id=job_id,
            mission_id=mission_id,
        )
        if not evidence_paths:
            return claimed
        missing = [path for path in claimed if not any(_paths_match(path, evidence) for evidence in evidence_paths)]
        return tuple(missing)

    def _strip_unsupported_claim_lines(self, response: str, missing: list[str]) -> str:
        kept: list[str] = []
        lines = response.splitlines()
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            if self.NEGATION_RE.search(line):
                kept.append(line)
                continue
            if any(self._claims_in(line, patterns) for _, _, patterns, _ in self.CLAIM_RULES):
                # Una afirmacion que termina en dos puntos introduce una salida: el bloque que la acompana es la
                # parte inventada y se retira con ella.
                if line.rstrip().endswith(":"):
                    probe = index
                    while probe < len(lines) and not lines[probe].strip():
                        probe += 1
                    if probe < len(lines) and lines[probe].lstrip().startswith("```"):
                        end = probe + 1
                        while end < len(lines) and not lines[end].lstrip().startswith("```"):
                            end += 1
                        index = min(end + 1, len(lines))
                continue
            kept.append(line)
        body = "\n".join(kept).strip()
        header = "\n".join(
            [
                "No tengo evidencia operacional suficiente para sostener una afirmacion de accion real.",
                "Claims bloqueados por falta de evidencia:",
                *[f"- {item}" for item in missing],
            ]
        )
        return f"{header}\n\nRespuesta parcial sin claims operativos:\n{body}".strip()


_PRESERVED_DIGEST_KEYS = frozenset(
    {"patch_digest", "files_digest", "base_files_digest", "content_digest", "contract_digest"}
)
_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{32,128}$")


def _sanitize_payload(payload: dict[str, object]) -> dict[str, object]:
    sanitized: dict[str, object] = {}
    for key, value in payload.items():
        key_str = str(key)
        if isinstance(value, (bool, int, float)) or value is None:
            sanitized[key_str] = value
        elif isinstance(value, str):
            stripped = value.strip()
            if key_str in _PRESERVED_DIGEST_KEYS and _HEX_DIGEST_RE.fullmatch(stripped):
                sanitized[key_str] = stripped
            else:
                sanitized[key_str] = redact_sensitive_text(value, 500)
        elif isinstance(value, (list, tuple)):
            sanitized[key_str] = [redact_sensitive_text(item, 240) for item in value[:20]]
        else:
            sanitized[key_str] = redact_sensitive_text(value, 500)
    return sanitized


def _extract_claim_paths(text: str) -> tuple[str, ...]:
    paths: list[str] = []
    for match in CLAIM_PATH_RE.finditer(text):
        raw = match.group("path").strip().strip("`'\"").strip(".,:;)")
        if raw:
            paths.append(raw.replace("\\", "/"))
    return tuple(paths)


def _authorized_evidence_paths(
    ledger: ToolEvidenceLedger,
    tools: tuple[str, ...],
    *,
    job_id: str,
    mission_id: str,
) -> tuple[str, ...]:
    required = set(tools)
    paths: list[str] = []
    for record in ledger.recent(limit=120, job_id=job_id, mission_id=mission_id):
        if record.tool_name not in required or not record.authorizes_operational_claim:
            continue
        paths.extend(_split_evidence_paths(record.affected_path))
        for key in ("path", "paths", "selected_paths", "affected_path"):
            value = record.sanitized_input.get(key)
            if isinstance(value, str):
                paths.extend(_split_evidence_paths(value))
            elif isinstance(value, (list, tuple)):
                for item in value:
                    paths.extend(_split_evidence_paths(str(item)))
    return tuple(dict.fromkeys(path for path in paths if path))


def _split_evidence_paths(raw: str) -> list[str]:
    return [part.strip().replace("\\", "/") for part in str(raw or "").split(",") if part.strip()]


def _paths_match(claimed: str, evidence: str) -> bool:
    left = _normalize_path_for_claim(claimed)
    right = _normalize_path_for_claim(evidence)
    if not left or not right:
        return False
    if left == right:
        return True
    if left.endswith(f"/{right}"):
        # Un claim con ruta especifica (foo/config.py) solo queda respaldado
        # si la evidencia aporta al menos el directorio padre; una evidencia
        # de basename puro (config.py) podria ser OTRO archivo homonimo.
        return "/" in right
    # Evidencia mas especifica que el claim (abs vs rel) si respalda.
    return right.endswith(f"/{left}")


def _normalize_path_for_claim(path: str) -> str:
    return path.strip().strip("`'\"").strip(".,:;)").replace("\\", "/").strip("/").lower()


def _artifacts_from_result(result) -> dict[str, object]:
    artifacts = getattr(result, "artifacts", {}) if result is not None else {}
    return dict(artifacts if isinstance(artifacts, dict) else {})


def _extract_path(artifacts: dict[str, object]) -> str:
    for key in ("path", "affected_path"):
        value = artifacts.get(key)
        if isinstance(value, str):
            return value.replace("\\", "/")
    for key in ("paths", "selected_paths", "applied_paths", "restored_paths"):
        value = artifacts.get(key)
        if isinstance(value, (list, tuple)) and value:
            return ", ".join(str(item).replace("\\", "/") for item in value[:6])
    return ""


def _tool_authorizes_claim(tool_name: str) -> bool:
    return tool_name not in {
        "emit_report",
        "final_report",
        "close_job",
        "close_mission",
        "summarize_changes",
        "summarize_validation",
        "response_guard",
    }


def _resolve_test_outcome(tool_name: str, outcome: str, artifacts: dict[str, object]) -> str:
    """Outcome de validacion para herramientas de test.

    Usa el outcome explicito si viene; si no, lo deriva del returncode de los
    artifacts (compat con rutas que solo registran returncode). Para
    herramientas no-test devuelve "".
    """
    if tool_name not in TEST_EXECUTION_TOOLS:
        return str(outcome or "").strip().lower()
    resolved = str(outcome or "").strip().lower()
    if resolved:
        return resolved
    raw_rc = artifacts.get("returncode")
    rc_text = str(raw_rc).strip() if raw_rc is not None else ""
    if rc_text == "":
        return "unknown"
    try:
        # int(str) en vez de int(object): preserva returncodes negativos
        # (procesos terminados por senal) sin disparar reportArgumentType.
        return "pass" if int(rc_text) == 0 else "fail"
    except (TypeError, ValueError):
        return "unknown"


def _safe_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0
