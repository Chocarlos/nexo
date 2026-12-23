from __future__ import annotations

import json
import re
from dataclasses import dataclass

JSON_BLOCK_RE = re.compile(r"```json\s*(?P<body>\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class StructuredEvidence:
    path: str
    summary: str = ""
    line_hint: int = 0


@dataclass(frozen=True)
class StructuredFileChange:
    operation: str
    path: str
    content: str = ""
    new_path: str = ""
    reason: str = ""
    # Edicion quirurgica en JSON: pares (search, replace) en lugar de `content` completo.
    edits: tuple[tuple[str, str], ...] = ()
    edits_error: str = ""


@dataclass(frozen=True)
class StructuredPatchOutput:
    type: str
    diagnosis: str
    root_cause: str
    evidence: tuple[StructuredEvidence, ...]
    changes: tuple[StructuredFileChange, ...]
    verification_steps: tuple[str, ...]
    risk_level: str


@dataclass(frozen=True)
class StructuredReviewFinding:
    severity: str
    path: str
    line: int = 0
    summary: str = ""
    recommendation: str = ""


@dataclass(frozen=True)
class StructuredReviewOutput:
    type: str
    findings: tuple[StructuredReviewFinding, ...]
    evidence: tuple[StructuredEvidence, ...]
    tests_or_validation: tuple[str, ...]
    conclusion: str


class StructuredOutputParser:
    def parse_json_block(self, response_text: str) -> dict[str, object] | None:
        for match in JSON_BLOCK_RE.finditer(response_text):
            body = (match.group("body") or "").strip()
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
        stripped = response_text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                return None
            return payload if isinstance(payload, dict) else None
        return None

    def parse_patch_output(self, response_text: str) -> StructuredPatchOutput | None:
        payload = self.parse_json_block(response_text)
        if not payload:
            return None
        raw_changes = payload.get("changes", [])
        if not isinstance(raw_changes, list) or not raw_changes:
            return None
        changes = tuple(self._parse_file_change(item) for item in raw_changes if isinstance(item, dict))
        evidence = self._parse_evidence(payload.get("evidence", []))
        verification_steps = self._parse_string_list(payload.get("verification_steps", []))
        if not changes:
            return None
        return StructuredPatchOutput(
            type=str(payload.get("type", "debug_fix") or "debug_fix"),
            diagnosis=str(payload.get("diagnosis", "") or ""),
            root_cause=str(payload.get("root_cause", "") or ""),
            evidence=evidence,
            changes=changes,
            verification_steps=verification_steps,
            risk_level=str(payload.get("risk_level", "medium") or "medium"),
        )

    def parse_review_output(self, response_text: str) -> StructuredReviewOutput | None:
        payload = self.parse_json_block(response_text)
        if not payload:
            return None
        raw_findings = payload.get("findings", [])
        if not isinstance(raw_findings, list) or not raw_findings:
            return None
        findings = tuple(self._parse_review_finding(item) for item in raw_findings if isinstance(item, dict))
        evidence = self._parse_evidence(payload.get("evidence", []))
        tests_or_validation = self._parse_string_list(payload.get("tests_or_validation", []))
        if not findings:
            return None
        return StructuredReviewOutput(
            type=str(payload.get("type", "review") or "review"),
            findings=findings,
            evidence=evidence,
            tests_or_validation=tests_or_validation,
            conclusion=str(payload.get("conclusion", "") or ""),
        )

    def fallback_from_markdown(self, response_text: str):
        from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher

        class _NoopProjectContext:
            profile = type("_Profile", (), {"root_path": None})()

            @staticmethod
            def resolve_path(path: str):
                raise ValueError(path)

        patcher = RepoPatcher.__new__(RepoPatcher)
        patcher.project_context = _NoopProjectContext()
        patcher.risk_policy = None
        changes = RepoPatcher._extract_markdown_changes(patcher, response_text)
        if not changes:
            return None
        return PendingPatch(
            changes=tuple(
                ProposedFileChange(
                    path=change.path,
                    content=change.content,
                    language=change.language,
                    operation=change.operation,
                    new_path=change.new_path,
                    reason=change.reason,
                )
                for change in changes
            ),
            source_excerpt=response_text[:1200],
        )

    def parse_file_change(self, payload: dict[str, object]) -> StructuredFileChange:
        return self._parse_file_change(payload)

    @staticmethod
    def _parse_file_change(payload: dict[str, object]) -> StructuredFileChange:
        content = str(payload.get("content", "") or "")
        edits, edits_error = StructuredOutputParser._parse_edits(payload.get("edits"), has_content=bool(content))
        return StructuredFileChange(
            operation=str(payload.get("operation", "replace") or "replace"),
            path=str(payload.get("path", "") or ""),
            content=content,
            new_path=str(payload.get("new_path", "") or ""),
            reason=str(payload.get("reason", "") or ""),
            edits=edits,
            edits_error=edits_error,
        )

    @staticmethod
    def _parse_edits(raw_edits: object, *, has_content: bool) -> tuple[tuple[tuple[str, str], ...], str]:
        """`edits`: lista de {search, replace}. Devuelve (pares, error); un error invalida el cambio."""
        if raw_edits is None:
            return (), ""
        if has_content:
            return (), "content y edits son excluyentes: entrega uno solo."
        if not isinstance(raw_edits, list) or not raw_edits:
            return (), "edits debe ser una lista no vacia de objetos {search, replace}."
        pairs: list[tuple[str, str]] = []
        for item in raw_edits:
            if (
                not isinstance(item, dict)
                or type(item.get("search")) is not str
                or type(item.get("replace")) is not str
            ):
                return (), "cada elemento de edits debe ser un objeto con search y replace de tipo string."
            pairs.append((item["search"], item["replace"]))
        return tuple(pairs), ""

    @staticmethod
    def _parse_review_finding(payload: dict[str, object]) -> StructuredReviewFinding:
        return StructuredReviewFinding(
            severity=str(payload.get("severity", "medium") or "medium"),
            path=str(payload.get("path", "") or ""),
            line=int(payload.get("line", 0) or 0),
            summary=str(payload.get("summary", "") or ""),
            recommendation=str(payload.get("recommendation", "") or ""),
        )

    @staticmethod
    def _parse_evidence(raw_items: object) -> tuple[StructuredEvidence, ...]:
        if not isinstance(raw_items, list):
            return ()
        items: list[StructuredEvidence] = []
        for item in raw_items:
            if isinstance(item, str):
                items.append(StructuredEvidence(path=item))
            elif isinstance(item, dict):
                items.append(
                    StructuredEvidence(
                        path=str(item.get("path", "") or ""),
                        summary=str(item.get("summary", "") or ""),
                        line_hint=int(item.get("line_hint", 0) or 0),
                    )
                )
        return tuple(items)

    @staticmethod
    def _parse_string_list(raw_items: object) -> tuple[str, ...]:
        if not isinstance(raw_items, list):
            return ()
        return tuple(str(item).strip() for item in raw_items if str(item).strip())
