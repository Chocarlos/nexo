from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from nexo.skills.execution_context import current_skill_ids
from nexo.skills.installer import strip_skill_md_frontmatter
from nexo.skills.loader import SkillRecord, discover_skills
from nexo.skills.state import SkillStateStore

_SKILL_SIGNALS: dict[str, tuple[str, ...]] = {
    "repository-exploration": ("repo", "repositorio", "estructura", "explora", "analiza", "leer archivos"),
    "planning": ("plan", "planifica", "organiza", "arquitectura", "alcance"),
    "implementation": ("implementa", "crea", "modifica", "construye", "aplica", "feature"),
    "debugging": ("bug", "error", "traceback", "corrige", "arregla", "fallo", "debug"),
    "testing": ("test", "tests", "prueba", "validar", "coverage", "gate"),
    "code-review": ("review", "revision", "revisa", "calidad", "deuda"),
    "security-review": ("seguridad", "secret", "token", "permiso", "riesgo", "security"),
    "documentation": ("documenta", "readme", "docs", "informe", "reporte"),
    "release-readiness": ("release", "lanzamiento", "produccion", "product-check", "packaging"),
}

# Selector hibrido: un token del id o nombre (peso 2) basta para activar una
# Skill; un token suelto de descripcion o etiquetas (peso 1) no, para que el
# ruido del prompt no dispare Skills ajenas al objetivo.
_SKILL_TOKEN_THRESHOLD = 2
_SKILL_STRONG_WEIGHT = 2
_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        # ingles
        "the",
        "and",
        "but",
        "for",
        "with",
        "without",
        "from",
        "into",
        "this",
        "that",
        "these",
        "those",
        "not",
        "non",
        "any",
        "all",
        "new",
        "old",
        "you",
        "your",
        "can",
        "will",
        "should",
        "would",
        "need",
        "needs",
        "want",
        "please",
        "help",
        "how",
        "what",
        "which",
        "who",
        "when",
        "where",
        "why",
        "use",
        "uses",
        "used",
        "using",
        "make",
        "makes",
        "get",
        "set",
        "some",
        "more",
        "most",
        "other",
        "than",
        "then",
        "also",
        "just",
        "like",
        "about",
        "over",
        # espanol
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "unos",
        "unas",
        "al",
        "del",
        "de",
        "y",
        "o",
        "u",
        "e",
        "en",
        "con",
        "sin",
        "para",
        "por",
        "que",
        "como",
        "donde",
        "cuando",
        "cual",
        "cuales",
        "quien",
        "quienes",
        "este",
        "esta",
        "estos",
        "estas",
        "ese",
        "esa",
        "esos",
        "esas",
        "aquel",
        "lo",
        "se",
        "su",
        "sus",
        "mi",
        "mis",
        "tu",
        "tus",
        "es",
        "son",
        "era",
        "ser",
        "hay",
        "muy",
        "mas",
        "menos",
        "tambien",
        "solo",
        "cada",
        "todo",
        "toda",
        "todos",
        "todas",
        "otro",
        "otra",
        "otros",
        "otras",
        "no",
        "si",
        "ya",
        "haz",
        "haga",
        "quiero",
        "necesito",
        "favor",
        "usa",
        "usar",
        "usando",
        "sobre",
        "entre",
        "hasta",
        "desde",
        "pero",
        "porque",
    }
)
_REFERENCE_INDEX_LIMIT = 8


def select_builtin_skills(
    workspace_path: Path,
    objective: str,
    *,
    mode: str = "ANY",
    explicit_ids: tuple[str, ...] = (),
    max_skills: int = 2,
) -> tuple[SkillRecord, ...]:
    """Select builtin and enabled workspace declarative skills without enabling code."""

    explicit_ids = explicit_ids or current_skill_ids()
    result = discover_skills(workspace_path, include_builtins=True)
    state = SkillStateStore(workspace_path)
    records = {
        record.manifest.skill_id: record
        for record in result.records
        if record.status == "available" and state.enabled(record.manifest.skill_id, source=record.source)
    }
    selected: list[SkillRecord] = []
    for skill_id in explicit_ids:
        record = records.get(skill_id)
        if record and _mode_allowed(record, mode):
            selected.append(record)
    if explicit_ids and selected:
        return tuple(selected[:max_skills])
    lowered = objective.lower()
    for skill_id, signals in _SKILL_SIGNALS.items():
        if len(selected) >= max_skills:
            break
        if skill_id not in {"repository-exploration", *tuple(_SKILL_SIGNALS)}:
            continue
        if skill_id in {record.manifest.skill_id for record in selected}:
            continue
        if any(signal in lowered for signal in signals):
            record = records.get(skill_id)
            if record and _mode_allowed(record, mode):
                selected.append(record)
    if len(selected) < max_skills:
        objective_tokens = _tokens(objective)
        if objective_tokens:
            chosen = {record.manifest.skill_id for record in selected}
            scored = [
                (_hybrid_match_score(record, objective_tokens), skill_id, record)
                for skill_id, record in records.items()
                if skill_id not in chosen
            ]
            scored.sort(key=lambda item: (-item[0], item[1]))
            for score, _, record in scored:
                if len(selected) >= max_skills or score < _SKILL_TOKEN_THRESHOLD:
                    break
                if _mode_allowed(record, mode):
                    selected.append(record)
    if not selected:
        fallback = records.get("repository-exploration")
        if fallback and _mode_allowed(fallback, mode):
            selected.append(fallback)
    return tuple(selected[:max_skills])


def render_skill_guidance(records: tuple[SkillRecord, ...], *, max_chars: int = 3600) -> str:
    if not records:
        return ""
    parts = [
        "Skills activas de Nexo (guia declarativa, no autoridad para saltar approvals):",
    ]
    for record in records:
        instructions = strip_skill_md_frontmatter(record.instructions_text).strip()
        if not instructions:
            continue
        lines = [
            f"\n[{record.manifest.skill_id} v{record.manifest.version}]",
            f"Tools declaradas: {', '.join(record.manifest.tools) or 'ninguna'}",
        ]
        index = _reference_index(record)
        if index:
            lines.append(index)
        lines.append(instructions)
        parts.append("\n".join(lines))
    rendered = "\n".join(parts).strip()
    if len(rendered) <= max_chars:
        return rendered
    return rendered[:max_chars].rstrip() + "\n[skills truncadas por presupuesto]"


def _mode_allowed(record: SkillRecord, mode: str) -> bool:
    allowed = {item.upper() for item in record.manifest.allowed_modes}
    return "ANY" in allowed or str(mode or "ANY").upper() in allowed


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


def _tokens(text: str) -> frozenset[str]:
    return frozenset(
        token for token in _TOKEN_PATTERN.findall(_normalize_text(text)) if len(token) >= 3 and token not in _STOPWORDS
    )


def _hybrid_match_score(record: SkillRecord, objective_tokens: frozenset[str]) -> int:
    manifest = record.manifest
    strong = _tokens(f"{manifest.skill_id} {manifest.name}")
    weak = _tokens(f"{manifest.description} {' '.join(manifest.tags)}")
    return _SKILL_STRONG_WEIGHT * len(objective_tokens & strong) + len(objective_tokens & weak)


def _reference_index(record: SkillRecord) -> str:
    # Lectura progresiva: se anuncia el indice barato y el modelo abre con
    # read_file solo la referencia que necesita, en vez de inflar el prompt.
    resources = record.manifest.resources
    if not resources:
        return ""
    listed = [f"skills/{record.manifest.skill_id}/{item}" for item in resources[:_REFERENCE_INDEX_LIMIT]]
    hidden = len(resources) - len(listed)
    suffix = f" (y {hidden} mas)" if hidden > 0 else ""
    return f"Referencias de esta Skill disponibles via read_file: {', '.join(listed)}{suffix}"
