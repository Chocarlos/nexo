"""Compactacion semantica de la conversacion (`/compact`, Ola D).

Reemplaza el resumen rodante por un resumen ESTRUCTURADO que conserva lo que un asistente necesita
para continuar: objetivo activo, archivos leidos/modificados, decisiones tomadas y errores pendientes.
El trim automatico de `ConversationMemory` (sin LLM) sigue siendo el fallback cuando no se compacta.

Construye el prompt y valida/acota la respuesta; el comando y el flujo del turno llaman al modelo.
Los recolectores consultan la evidencia registrada como apoyo de mejor esfuerzo.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from nexo.redaction import redact_sensitive_text

SUMMARY_HEADER = "Resumen compactado (/compact):"
SECTION_TITLES = (
    "OBJETIVO ACTIVO:",
    "ARCHIVOS LEIDOS Y MODIFICADOS:",
    "DECISIONES TOMADAS:",
    "ERRORES PENDIENTES:",
)
EMPTY_SECTION = "- (sin datos)"
MAX_TRANSCRIPT_CHARS = 24000
MAX_MESSAGE_CHARS = 2000
MAX_FOCUS_CHARS = 300
MIN_SECTION_CHARS = 80
_TITLE_NOISE = "#*_ \t`>"


class CompactionError(ValueError):
    """La respuesta del modelo no se pudo convertir en un resumen valido."""


def build_compaction_messages(
    messages: Sequence[dict[str, object]],
    summary: str,
    *,
    summary_max_chars: int,
    focus: str = "",
) -> list[dict[str, str]]:
    """Mensajes para el modelo compactador. El contenido sale redactado (sin secretos)."""
    lines: list[str] = []
    if summary.strip():
        lines.append(
            "Resumen previo de la sesion:\n" + _clip(redact_sensitive_text(summary), MAX_TRANSCRIPT_CHARS // 4)
        )
    transcript: list[str] = []
    for item in messages:
        role = "Usuario" if item.get("role") == "user" else "Asistente"
        text = _clip(redact_sensitive_text(str(item.get("content", ""))), MAX_MESSAGE_CHARS)
        transcript.append(f"{role}: {text}")
    body = "\n\n".join(transcript)
    if len(body) > MAX_TRANSCRIPT_CHARS:
        body = "[...mensajes anteriores omitidos...]\n" + body[-MAX_TRANSCRIPT_CHARS:]  # lo reciente pesa mas
    if body:
        lines.append("Conversacion reciente:\n" + body)
    focus_text = _clip(redact_sensitive_text(focus).strip(), MAX_FOCUS_CHARS)
    system = (
        "Eres el compactador de contexto de Nexo. Resume la conversacion tecnica para que otro asistente "
        "pueda continuar sin perder nada importante. Responde en espanol y SOLO con estas cuatro secciones, "
        "en este orden y con estos titulos exactos:\n"
        + "\n".join(SECTION_TITLES)
        + "\nReglas: una vineta '- ' por dato; si una seccion no aplica escribe '- (sin datos)'; en "
        "ARCHIVOS indica 'leido' o 'modificado' junto a cada ruta; conserva rutas, nombres de funciones, "
        "comandos y mensajes de error exactos; no inventes nada que no aparezca en la conversacion; no "
        f"incluyas secretos; maximo {summary_max_chars} caracteres en total."
    )
    if focus_text:
        system += f"\nPrioriza lo relacionado con: {focus_text}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(lines) or "(conversacion vacia)"},
    ]


def parse_compaction(raw: str, *, max_chars: int) -> str:
    """Valida la respuesta del compactador y la acota a `max_chars` conservando las 4 secciones."""
    sections = _split_sections(raw)
    if not any(sections[title] for title in SECTION_TITLES):
        raise CompactionError("el modelo no devolvio las secciones esperadas")
    overhead = len(SUMMARY_HEADER) + sum(len(title) + 2 for title in SECTION_TITLES) + len(SECTION_TITLES)
    budget = max(MIN_SECTION_CHARS, (max_chars - overhead) // len(SECTION_TITLES))
    parts = [SUMMARY_HEADER]
    for title in SECTION_TITLES:
        body = _fit_lines(sections[title] or [EMPTY_SECTION], budget)
        parts.append(f"{title}\n{body}")
    result = "\n".join(parts)
    return result[:max_chars] if max_chars > 0 else result


def _split_sections(raw: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {title: [] for title in SECTION_TITLES}
    current: str | None = None
    for line in raw.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            continue
        title = _title_of(stripped)
        if title is not None:
            current = title
            remainder = _after_title(stripped, title)
            if remainder:
                sections[current].append(_as_bullet(remainder))
            continue
        if current is not None and stripped:
            sections[current].append(_as_bullet(stripped))
    return sections


def _as_bullet(text: str) -> str:
    """Normaliza a vineta '- ' (acepta '-', '*', '•' y lineas sin vineta)."""
    for marker in ("- ", "* ", "• "):
        if text.startswith(marker):
            return "- " + text[len(marker) :].strip()
    return f"- {text}"


def _title_of(stripped_line: str) -> str | None:
    candidate = stripped_line.strip(_TITLE_NOISE).upper()
    for title in SECTION_TITLES:
        if candidate.startswith(title) or candidate.startswith(title.rstrip(":")):
            return title
    return None


def _after_title(stripped_line: str, title: str) -> str:
    cleaned = stripped_line.strip(_TITLE_NOISE)
    match = re.match(re.escape(title.rstrip(":")) + r"\s*:?\**\s*(.*)$", cleaned, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _fit_lines(lines: list[str], budget: int) -> str:
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        line = _clip(line, max(40, budget // 2))
        cost = len(line) + 1
        if used + cost > budget and kept:
            kept.append(f"- ... ({len(lines) - index} mas)")
            break
        kept.append(line)
        used += cost
    return "\n".join(kept)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


# --- Anclaje determinista de evidencia (#0229) ---
#
# El resumen del compactador depende de lo que el modelo recuerde del texto
# libre; el ledger y el patcher registran lo que REALMENTE se leyo y parcheo.
# La fusion ancla la seccion ARCHIVOS con precision de registro.

_TURN_EVIDENCE_SOURCES = frozenset({"turn_tool_loop", "turn_prepass", "response_cycle", "agent_runtime"})
_ANCHOR_MAX_PATHS = 20
_ANCHOR_MAX_PATCHES = 10
_FILES_SECTION = SECTION_TITLES[1]


def collect_read_paths(ledger: Any) -> list[str]:
    """Rutas leidas por el turno segun el ``ToolEvidenceLedger`` (recientes).

    Limitacion documentada: el ledger es global del profile y los records del
    loop llevan ``job_id`` vacio, asi que se filtra por source del turno y se
    topea; sin ledger o ante fallo -> vacio (nunca rompe la compactacion).
    """
    if ledger is None or not callable(getattr(ledger, "recent", None)):
        return []
    try:
        records = list(ledger.recent(limit=200))
    except Exception:  # noqa: BLE001 - el anclaje es best-effort
        return []
    paths: list[str] = []
    for record in reversed(records):
        if not getattr(record, "ok", False):
            continue
        if str(getattr(record, "source", "")) not in _TURN_EVIDENCE_SOURCES:
            continue
        for path in str(getattr(record, "affected_path", "") or "").split(","):
            path = path.strip()
            if path and path not in paths:
                paths.append(path)
        if len(paths) >= _ANCHOR_MAX_PATHS:
            break
    return paths[:_ANCHOR_MAX_PATHS]


def collect_modified_paths(patcher: Any) -> list[str]:
    """Rutas parcheadas segun el ``PatchRecordStore`` del patcher (recientes)."""
    store = getattr(patcher, "record_store", None)
    if store is None or not callable(getattr(store, "list_all", None)):
        return []
    try:
        records = list(store.list_all())
    except Exception:  # noqa: BLE001 - el anclaje es best-effort
        return []
    paths: list[str] = []
    for record in reversed(records[-_ANCHOR_MAX_PATCHES:]):
        for raw in tuple(getattr(record, "affected_paths", ()) or ()):
            path = str(raw).strip()
            if path and path not in paths:
                paths.append(path)
    return paths


def anchor_evidence_in_summary(
    summary: str,
    *,
    read_paths: Sequence[str],
    modified_paths: Sequence[str],
    max_chars: int,
) -> str:
    """Fusiona las rutas REALES del ledger/patcher en la seccion ARCHIVOS.

    Vinetas marcadas ``[registro determinista]`` sin duplicar rutas que el
    resumen ya menciona; re-ajusta el presupuesto por seccion. El texto sin
    seccion del fallback se conserva al principio del objetivo.
    """
    summary = redact_sensitive_text(summary)
    read = list(dict.fromkeys(redact_sensitive_text(str(path)).strip() for path in read_paths if str(path).strip()))
    modified = list(
        dict.fromkeys(redact_sensitive_text(str(path)).strip() for path in modified_paths if str(path).strip())
    )
    if not read and not modified:
        return summary
    sections = _split_sections(summary)
    existing = " ".join(sections[_FILES_SECTION])
    bullets: list[str] = []

    def mentioned(path: str) -> bool:
        return re.search(r"(?<![\w./\\-])" + re.escape(path) + r"(?![\w./\\-])", existing) is not None

    new_mods = [path for path in modified if not mentioned(path)]
    new_reads = [path for path in read if not mentioned(path) and path not in new_mods]
    bullets.extend(f"- [registro determinista] modificado: {path} (patch record)" for path in new_mods)
    bullets.extend(f"- [registro determinista] leido: {path} (ledger)" for path in new_reads[:_ANCHOR_MAX_PATHS])
    if not bullets:
        return summary
    preamble: list[str] = []
    for line in summary.splitlines():
        if _title_of(line.strip()) is not None:
            break
        if line.strip() and line.strip() != SUMMARY_HEADER:
            preamble.append(_as_bullet(line.strip()))
    sections[SECTION_TITLES[0]] = preamble + sections[SECTION_TITLES[0]]
    # La evidencia se coloca primero: un resumen del modelo ya lleno no debe expulsarla.
    sections[_FILES_SECTION] = bullets + [line for line in sections[_FILES_SECTION] if line != EMPTY_SECTION]
    overhead = len(SUMMARY_HEADER) + sum(len(title) + 2 for title in SECTION_TITLES) + len(SECTION_TITLES)
    budget = max(MIN_SECTION_CHARS, (max_chars - overhead) // len(SECTION_TITLES))
    parts = [SUMMARY_HEADER]
    for title in SECTION_TITLES:
        body = _fit_lines(sections[title] or [EMPTY_SECTION], budget)
        parts.append(f"{title}\n{body}")
    result = "\n".join(parts)
    return result[:max_chars] if max_chars > 0 else result
