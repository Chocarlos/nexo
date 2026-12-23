from __future__ import annotations

import re
from dataclasses import dataclass

# Assignment-style secrets: api_key=..., OPENAI_API_KEY=..., password = ...
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b((?:[a-z0-9]+[_-]+)*(?:api[_-]?key|secret[_-]?key|access[_-]?key|client[_-]?secret|token|secret|password|passwd|authorization|auth[_-]?token))\s*[:=]\s*(?:'[^'\r\n]+'|\"[^\"\r\n]+\"|[^\s,;'\"\r\n]+)"
)
SECRET_MAPPING_RE = re.compile(
    r"(?i)((?:['\"])(?:[a-z0-9]+[_-]+)*(?:api[_-]?key|secret[_-]?key|access[_-]?key|client[_-]?secret|token|secret|password|passwd|authorization|auth[_-]?token)(?:['\"])\s*:\s*)(['\"])([^'\"]+)\2"
)
# Generic long token-like values. Mixed letters+digits trigger at 32 chars;
# one-class runs trigger at 48 chars when they are not a repeated filler char.
# Nota: deliberadamente NO se redactan runs mono-clase (p.ej. "x"*200): no son
# secretos y dispararian falsos positivos sobre texto/relleno normal. Las claves
# de una sola clase reales se capturan por su asignacion (SECRET_ASSIGNMENT_RE)
# o por su forma de proveedor (KNOWN_SECRET_PATTERNS).
HIGH_ENTROPY_TOKEN_RE = re.compile(
    r"\b(?:(?=[A-Za-z0-9_\-]{32,}\b)(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9_\-]{32,}|[A-Za-z0-9_\-]{48,})\b"
)

# Provider-specific and structural secret shapes. Order matters: more specific
# patterns first so the placeholder is informative.
KNOWN_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Una cabecera explicita identifica la credencial aunque sea corta, sin
    # digitos ni padding. Fuera de una cabecera se conserva lenguaje natural.
    (
        re.compile(r"""(?i)(\b(?:proxy-)?authorization["']?\s*[:=]\s*["']?Basic\s+)[A-Za-z0-9+/]+={0,2}"""),
        r"\1[REDACTED_TOKEN]",
    ),
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\bghp_[A-Za-z0-9]{16,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}"), "Bearer [REDACTED_TOKEN]"),
    # Basic auth: `Authorization: Basic <base64>`. SECRET_ASSIGNMENT_RE redacta la
    # clave pero su valor para en el espacio (`Authorization=[REDACTED] <base64>`),
    # dejando SOBREVIVIR el base64 (user:password). Este patron corre antes y captura
    # el token completo. Lookahead `[\d=]` exige forma base64 (digito o padding) para
    # no redactar frases en lenguaje natural ("Basic internationalization").
    (re.compile(r"(?i)\bBasic\s+(?=[A-Za-z0-9+/]*[\d=])[A-Za-z0-9+/]{16,}={0,2}"), "Basic [REDACTED_TOKEN]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    # Connection strings: scheme://user:password@host
    (re.compile(r"\b([a-z][a-z0-9+.\-]*://[^\s:/@]+):([^\s:/@]+)@"), r"\1:[REDACTED]@"),
    (re.compile(r"(?i)(AccountKey|SharedAccessKey|Pwd|Password)=([^;\s]+)"), r"\1=[REDACTED]"),
)


def redact_sensitive_text(text: object, max_chars: int | None = None) -> str:
    """Redact secrets from text before it is logged, reported or persisted.

    Applies provider-specific patterns first (so placeholders stay informative),
    then assignment-style secrets, then a generic high-entropy fallback. This
    function must never leak the original secret in any branch.
    """
    rendered = str(text or "")
    for pattern, replacement in KNOWN_SECRET_PATTERNS:
        rendered = pattern.sub(replacement, rendered)
    rendered = SECRET_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", rendered)
    rendered = SECRET_MAPPING_RE.sub(_redact_secret_mapping_match, rendered)
    rendered = HIGH_ENTROPY_TOKEN_RE.sub(_redact_high_entropy_match, rendered)
    if max_chars is not None and max_chars >= 0 and len(rendered) > max_chars:
        return rendered[:max_chars] + "\n[contenido truncado]"
    return rendered


def redact_known_secrets(text: object, max_chars: int | None = None) -> str:
    """Como ``redact_sensitive_text`` pero SIN la heuristica generica de alta entropia.

    Para identificadores estructurales (rutas, ids de nodo): esa heuristica reemplaza cualquier palabra larga, y un
    nombre de archivo largo (``test_bridge_attachment_extraction_update``) pasaba a ``[REDACTED_TOKEN]``; varios
    archivos distintos colapsaban en el mismo id. Los secretos con forma reconocible (claves de proveedor, JWT,
    asignaciones ``clave=valor``, cadenas de conexion) siguen redactandose.
    """
    rendered = str(text or "")
    for pattern, replacement in KNOWN_SECRET_PATTERNS:
        rendered = pattern.sub(replacement, rendered)
    rendered = SECRET_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", rendered)
    rendered = SECRET_MAPPING_RE.sub(_redact_secret_mapping_match, rendered)
    if max_chars is not None and max_chars >= 0 and len(rendered) > max_chars:
        return rendered[:max_chars] + "\n[contenido truncado]"
    return rendered


def contains_secret(text: object) -> bool:
    """True if the raw text appears to contain a secret (pre-redaction check)."""
    rendered = str(text or "")
    if (
        SECRET_ASSIGNMENT_RE.search(rendered)
        or SECRET_MAPPING_RE.search(rendered)
        or any(_is_high_entropy_token(match.group(0)) for match in HIGH_ENTROPY_TOKEN_RE.finditer(rendered))
    ):
        return True
    return any(pattern.search(rendered) for pattern, _ in KNOWN_SECRET_PATTERNS)


def count_secrets(text: object) -> int:
    rendered = str(text or "")
    total = len(SECRET_ASSIGNMENT_RE.findall(rendered))
    total += len(SECRET_MAPPING_RE.findall(rendered))
    total += sum(1 for match in HIGH_ENTROPY_TOKEN_RE.finditer(rendered) if _is_high_entropy_token(match.group(0)))
    for pattern, _ in KNOWN_SECRET_PATTERNS:
        total += len(pattern.findall(rendered))
    return total


def _is_high_entropy_token(token: str) -> bool:
    return len(set(token)) > 1


def _redact_high_entropy_match(match: re.Match[str]) -> str:
    token = match.group(0)
    if not _is_high_entropy_token(token):
        return token
    return "[REDACTED_TOKEN]"


def _redact_secret_mapping_match(match: re.Match[str]) -> str:
    replacement = match.group(3) if match.group(3).startswith("[REDACTED") else "[REDACTED]"
    return f"{match.group(1)}{match.group(2)}{replacement}{match.group(2)}"


# Campos estructurales que DEBEN persistirse crudos para operar (IDs/rutas/digests
# son claves de lookup; redactarlos los corromperia). Se detectan por nombre EXACTO
# o por sufijo estructural, NO por subcadena: el match-por-subcadena dejaba crudos
# campos de texto libre inocentes (candidate, evidence, video... contienen "id")
# -> fuga de secreto-en-reposo. Default fail-closed: redactar lo desconocido.
_PERSIST_STRUCTURAL_EXACT = frozenset(
    {
        "id",
        "ids",
        "path",
        "paths",
        "dir",
        "dirs",
        "hash",
        "hashes",
        "digest",
        "digests",
        "generation",
        "lock_token",
        "token_hash",
        # Raiz de busqueda de las Skills de un job: una carpeta con un segmento largo (GUID, nombre con fecha) pasaba
        # por la heuristica de entropia y se persistia como ``.../[REDACTED_TOKEN]``.
        "skill_workspace",
    }
)
_PERSIST_STRUCTURAL_SUFFIXES = (
    "_id",
    "_ids",
    "_path",
    "_paths",
    "_dir",
    "_dirs",
    "_hash",
    "_hashes",
    "_digest",
    "_digests",
    "_generation",
)
_PERSIST_TEXT_FIELDS = frozenset(
    {
        "content",
        "context",
        "output",
        "stdout",
        "stderr",
        "preview",
        "report",
        "summary",
        "reason",
        "message",
        "input_query",
        "objective",
        "final_result",
        "planner_raw_response",
    }
)


def _is_structural_field(field: str) -> bool:
    normalized = field.strip().lower()
    return normalized in _PERSIST_STRUCTURAL_EXACT or normalized.endswith(_PERSIST_STRUCTURAL_SUFFIXES)


def _redact_structural_entry(item: object) -> object:
    """Valor de un mapa estructural: sin la heuristica de entropia, pero con las formas de secreto conocidas.

    Un digest SHA-256 es un token de alta entropia por naturaleza; lo que lo distingue de un secreto es el campo que
    lo contiene. Las claves de proveedor, JWT, asignaciones ``clave=valor`` y cadenas de conexion se siguen
    redactando aunque aparezcan bajo un campo estructural.
    """
    if isinstance(item, str):
        return redact_known_secrets(item)
    if isinstance(item, (list, tuple)):
        return [_redact_structural_entry(entry) for entry in item]
    return redact_before_persist(item)


def redact_before_persist(value: object, *, field: str = "", sink: str = "") -> object:
    """Field-aware redaction applied before ANY persistence sink.

    Single source of truth shared by ``nexo.storage`` and
    ``nexo.runtime.storage``. Free-text fields and unknown strings are
    redacted (fail-closed); structural fields (ids/paths/hashes/digests) are
    preserved verbatim so they remain valid lookup keys instead of being
    clobbered to ``[REDACTED_TOKEN]``. ``sink`` is an advisory label for
    auditing / future per-sink policy; it does not change behaviour today.

    Un mapa bajo un campo estructural (``skill_digests: {skill_id: sha256}``,
    ``pre_patch_hash: {ruta: sha256}``) usa claves de DATOS: sus valores
    escalares heredan la clasificacion del campo, no la de la clave. Antes el
    digest se clasificaba por el id de la Skill y quedaba en ``[REDACTED_TOKEN]``
    (NEXO-dqb.9 / PJM #0208). Los contenedores anidados siguen la regla normal.
    """
    if isinstance(value, dict):
        structural_map = _is_structural_field(field)
        return {
            str(key): (
                _redact_structural_entry(item)
                if structural_map and isinstance(item, (str, list, tuple))
                else redact_before_persist(item, field=str(key), sink=sink)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_before_persist(item, field=field, sink=sink) for item in value]
    if isinstance(value, str):
        field_name = field.strip().lower()
        if field_name in {"sha256", "expected_sha256", "previous_sha256"} and re.fullmatch(r"[0-9a-fA-F]{64}", value):
            return value
        if field_name in _PERSIST_TEXT_FIELDS:
            return redact_sensitive_text(value)
        if _is_structural_field(field):
            return value
        return redact_sensitive_text(value)
    return value


# Nombre de clave que delata una credencial aunque su valor no tenga forma de token (una contrasena corta como
# ``hunter2``): el mismo vocabulario que SECRET_ASSIGNMENT_RE y SECRET_MAPPING_RE, anclado al nombre completo para
# no confundir ``max_tokens`` con ``token``.
SECRET_KEY_NAME_RE = re.compile(
    r"(?i)^(?:[a-z0-9]+[_-]+)*(?:api[_-]?key|secret[_-]?key|access[_-]?key|client[_-]?secret|token|secret|password|passwd|authorization|auth[_-]?token)$"
)


def redact_keyed_payload(value: object) -> object:
    """Redacta un payload JSON ya interpretado conservando su forma y su validez.

    Los textos bajo una clave con nombre de secreto se sustituyen por ``[REDACTED]`` (``redact_payload_tree`` solo
    mira valores y perderia ``{"password": "hunter2"}``); el resto de cadenas pasa por ``redact_sensitive_text``.
    Numeros, booleanos y claves que no son un nombre de secreto se conservan.
    """
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]"
            if isinstance(item, str) and SECRET_KEY_NAME_RE.match(str(key))
            else redact_keyed_payload(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_keyed_payload(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


# Claves de payload cuyo VALOR completo se censura en los sinks estructurados
# (timelines de reporting, conflictos multi-mission, auditoria git). Una sola
# fuente de verdad: agregar aqui una clave sensible nueva endurece TODOS los
# sinks que usan redact_payload_tree (NX-11).
SENSITIVE_PAYLOAD_KEYS = frozenset({"content", "source_excerpt", "pending_patch"})


def redact_payload_tree(
    value: object,
    *,
    blocked_keys: frozenset[str] | None = None,
    max_list_items: int | None = None,
    max_chars: int | None = None,
) -> object:
    """Traversal canonico de redaccion para payloads estructurados.

    Complementa a redact_before_persist (field-aware para los stores): los
    sinks de reporting/conflictos/git censuran claves completas a "[REDACTED]"
    y capan tamanos de lista/string. blocked_keys=None consulta
    SENSITIVE_PAYLOAD_KEYS en tiempo de llamada, para que extender esa
    constante se propague a todos los sinks sin tocar sus wrappers.
    """
    blocked = SENSITIVE_PAYLOAD_KEYS if blocked_keys is None else blocked_keys
    if isinstance(value, str):
        return redact_sensitive_text(value, max_chars) if max_chars is not None else redact_sensitive_text(value)
    if isinstance(value, dict):
        redacted: dict[str, object] = {}
        for key, item in value.items():
            if str(key).lower() in blocked:
                redacted[str(key)] = "[REDACTED]"
            else:
                redacted[str(key)] = redact_payload_tree(
                    item, blocked_keys=blocked_keys, max_list_items=max_list_items, max_chars=max_chars
                )
        return redacted
    if isinstance(value, (list, tuple)):
        items = list(value)
        if max_list_items is not None:
            items = items[:max_list_items]
        return [
            redact_payload_tree(item, blocked_keys=blocked_keys, max_list_items=max_list_items, max_chars=max_chars)
            for item in items
        ]
    return value


@dataclass(frozen=True)
class CloudFallbackPreview:
    """What would be sent to a cloud model, shown before any network call.

    Local-first promise: cloud egress is opt-in and auditable. The preview
    redacts before display and reports how many secrets were stripped so the
    user can make an informed approval.
    """

    purpose: str
    code_fragments: int
    file_paths: tuple[str, ...]
    secrets_detected: int
    redacted_payload: str
    approved: bool = False
    # Campos de transparencia para una aprobacion informada (RISK-001): el usuario
    # debe ver modelo destino, tokens estimados, coste y timeout antes de aprobar.
    model: str = ""
    estimated_tokens: int = 0
    timeout_s: int = 0
    cost_estimate: str = ""
    wire_redacted: bool = True

    def _cost_text(self) -> str:
        # No se fabrica un numero: si no hay tarifa configurada se declara honesto.
        return self.cost_estimate or "no disponible (sin tarifa configurada)"

    def to_dict(self) -> dict[str, object]:
        return {
            "purpose": self.purpose,
            "code_fragments": self.code_fragments,
            "file_paths": list(self.file_paths),
            "secrets_detected": self.secrets_detected,
            "approved": self.approved,
            "model": self.model,
            "estimated_tokens": self.estimated_tokens,
            "timeout_s": self.timeout_s,
            "cost_estimate": self._cost_text(),
            "wire_redacted": self.wire_redacted,
        }

    def to_approval_dict(self, *, max_payload_chars: int = 2000) -> dict[str, object]:
        data = self.to_dict()
        data["preview_rendered"] = self.render()
        data["redacted_payload_preview"] = redact_sensitive_text(self.redacted_payload, max_payload_chars)
        return data

    def render(self) -> str:
        timeout_text = f"{self.timeout_s}s" if self.timeout_s else "no configurado"
        lines = [
            "Cloud fallback requerido.",
            f"- modelo destino: {self.model or 'desconocido'}",
            f"- tokens estimados (prompt): ~{self.estimated_tokens}",
            f"- coste estimado: {self._cost_text()}",
            f"- timeout por intento: {timeout_text}",
            "Contexto a enviar:",
            f"- {self.code_fragments} fragmento(s) de codigo",
            (
                f"- {self.secrets_detected} secreto(s) detectados (redaccionados antes de enviar)"
                if self.wire_redacted
                else f"- {self.secrets_detected} secreto(s) detectados (se enviaran sin redaccion si apruebas)"
            ),
            f"- {len(self.file_paths)} ruta(s) de archivo",
            f"- proposito del envio: {self.purpose}",
            "¿Aprobar envio? (/approve para aprobar, /deny para rechazar)",
        ]
        if self.redacted_payload:
            lines.insert(-1, "Vista previa redactada:")
            lines.insert(-1, self.redacted_payload)
        return "\n".join(lines)


def build_cloud_fallback_preview(
    *,
    purpose: str,
    code_fragments: list[str] | tuple[str, ...],
    file_paths: list[str] | tuple[str, ...],
    max_chars: int = 4000,
    model: str = "",
    estimated_tokens: int = 0,
    timeout_s: int = 0,
    cost_estimate: str = "",
    wire_redacted: bool = True,
) -> CloudFallbackPreview:
    joined = "\n\n".join(str(fragment) for fragment in code_fragments)
    secrets = count_secrets(joined)
    redacted = redact_sensitive_text(joined, max_chars)
    return CloudFallbackPreview(
        purpose=purpose,
        code_fragments=len(code_fragments),
        file_paths=tuple(str(p) for p in file_paths),
        secrets_detected=secrets,
        redacted_payload=redacted,
        model=model,
        estimated_tokens=estimated_tokens,
        timeout_s=timeout_s,
        cost_estimate=cost_estimate,
        wire_redacted=wire_redacted,
    )
