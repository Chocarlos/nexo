from __future__ import annotations

import re
import unicodedata
from typing import Protocol

from nexo.conversation_scope import DEFAULT_CONVERSATION_TITLE, MAX_CONVERSATION_TITLE_CHARS
from nexo.redaction import redact_sensitive_text

_SENSITIVE_POSIX_ROOT = r"(?:Users|home|tmp|var|etc|opt|private|mnt|srv|workspace|root|usr|data|repo|secret)"
_FILE_URI_START = r"(?<!\w)file(?::|%3a)"
_HTTP_URL_RE = re.compile(r"(?<!\w)https?://[^\s\r\n\"'<>|;,\]\)}\\]+", re.IGNORECASE)
_WINDOWS_DRIVE_PATH_START = r"(?<![\w/])[a-z]:[\\/]"
_WINDOWS_NAMESPACE_PATH_START = r"(?<![\w\\])\\{2,}[?.][\\/]"
_FORWARD_WINDOWS_NAMESPACE_PATH_START = r"(?<![\w/:])/{2,}[?.]/"
_UNC_PATH_START = r"(?<![\w\\])\\{2,}(?=[^\\/\s:*?\"<>|]+[\\/][^\\/\r\n:*?\"<>|]+)"
_FORWARD_UNC_PATH_START = r"(?<![\w/:])/{2,}(?=[^\\/\s:*?\"<>|]+[\\/][^\\/\r\n:*?\"<>|]+)"
_POSIX_PATH_BOUNDARY = r"(?<![/\\][a-z]:)(?<![\w/])"
_CONTEXTUAL_POSIX_PATH_START = rf"{_POSIX_PATH_BOUNDARY}/(?![/\s])(?=[^/\r\n]*/)"
_ABSOLUTE_PATH_START = (
    rf"(?:{_WINDOWS_DRIVE_PATH_START}|{_WINDOWS_NAMESPACE_PATH_START}|"
    rf"{_FORWARD_WINDOWS_NAMESPACE_PATH_START}|{_UNC_PATH_START}|{_FORWARD_UNC_PATH_START}|"
    rf"{_CONTEXTUAL_POSIX_PATH_START})"
)
_QUOTED_ABSOLUTE_PATH_RES = (
    re.compile(rf'"{_ABSOLUTE_PATH_START}[^"\r\n]*"', re.IGNORECASE),
    re.compile(rf"'{_ABSOLUTE_PATH_START}[^'\r\n]*'", re.IGNORECASE),
)
_FULL_ABSOLUTE_PATH_RE = re.compile(
    rf"""^\s*(?:"""
    rf"""{_WINDOWS_DRIVE_PATH_START}[^\r\n:*?"<>|]*"""
    rf"""|{_WINDOWS_NAMESPACE_PATH_START}[^\r\n:*?"<>|]*"""
    rf"""|{_FORWARD_WINDOWS_NAMESPACE_PATH_START}[^\r\n:*?"<>|]*"""
    rf"""|{_UNC_PATH_START}[^\r\n:*?"<>|]*"""
    rf"""|{_FORWARD_UNC_PATH_START}[^\r\n:*?"<>|]*"""
    rf"""|{_CONTEXTUAL_POSIX_PATH_START}[^\r\n]*"""
    rf""")\s*$""",
    re.IGNORECASE,
)
_PAIRED_ABSOLUTE_PATH_RES = tuple(
    re.compile(
        rf"(?<={re.escape(opener)})\s*{_ABSOLUTE_PATH_START}[^\r\n]*(?={re.escape(closer)})",
        re.IGNORECASE,
    )
    for opener, closer in (("(", ")"), ("[", "]"), ("{", "}"), ("<", ">"))
)
_TERMINATED_ABSOLUTE_PATH_RE = re.compile(
    rf"{_ABSOLUTE_PATH_START}(?:[^\r\n]*\S)?(?=\s*(?:[,;|]|(?:-|->)\s))",
    re.IGNORECASE,
)
_QUOTED_FILE_URI_RES = (
    re.compile(rf'"{_FILE_URI_START}[^"\r\n]*"', re.IGNORECASE),
    re.compile(rf"'{_FILE_URI_START}[^'\r\n]*'", re.IGNORECASE),
)
_PAIRED_FILE_URI_RES = tuple(
    re.compile(
        rf"(?<={re.escape(opener)})\s*{_FILE_URI_START}[^\r\n]*(?={re.escape(closer)})",
        re.IGNORECASE,
    )
    for opener, closer in (("(", ")"), ("[", "]"), ("{", "}"), ("<", ">"))
)
_TERMINATED_FILE_URI_RE = re.compile(
    rf"{_FILE_URI_START}(?:[^\r\n]*\S)?(?=\s*(?:[,;|]|(?:-|->)\s))",
    re.IGNORECASE,
)
_FULL_FILE_URI_RE = re.compile(rf"^\s*{_FILE_URI_START}[^\r\n]*\s*$", re.IGNORECASE)
_TRAILING_FILE_URI_RE = re.compile(rf"{_FILE_URI_START}[^\r\n]*$", re.IGNORECASE)
_SENSITIVE_POSIX_TRAILING_PATH_START = rf"{_POSIX_PATH_BOUNDARY}/{_SENSITIVE_POSIX_ROOT}(?=/|$)"
_TRAILING_ABSOLUTE_PATH_RE = re.compile(
    rf"(?:{_WINDOWS_DRIVE_PATH_START}|{_WINDOWS_NAMESPACE_PATH_START}|"
    rf"{_FORWARD_WINDOWS_NAMESPACE_PATH_START}|{_UNC_PATH_START}|{_FORWARD_UNC_PATH_START}|"
    rf"{_SENSITIVE_POSIX_TRAILING_PATH_START})[^\r\n]*$",
    re.IGNORECASE,
)
_WINDOWS_FILE_PATH_WITH_SPACES_RE = re.compile(
    rf"""(?:{_WINDOWS_DRIVE_PATH_START}|{_WINDOWS_NAMESPACE_PATH_START}|"""
    rf"""{_FORWARD_WINDOWS_NAMESPACE_PATH_START}|{_UNC_PATH_START}|"""
    rf"""{_FORWARD_UNC_PATH_START})(?:[^\\/\r\n:*?"<>|]+[\\/])+"""
    r"""[^\\/\r\n:*?"<>|]*?\.[a-z0-9]{1,16}(?=$|[\s,;!?)\]}])""",
    re.IGNORECASE,
)
_POSIX_FILE_PATH_WITH_SPACES_RE = re.compile(
    rf"""{_POSIX_PATH_BOUNDARY}/{_SENSITIVE_POSIX_ROOT}"""
    r"""(?:/[^/\r\n"']+)+?\.[a-z0-9]{1,16}(?=$|[\s,;!?)\]}])""",
    re.IGNORECASE,
)
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(
    rf"(?:{_WINDOWS_DRIVE_PATH_START}[^\s]+|{_WINDOWS_NAMESPACE_PATH_START}[^\s]+|"
    rf"{_FORWARD_WINDOWS_NAMESPACE_PATH_START}[^\s]+|{_UNC_PATH_START}[^\s]+|"
    rf"{_FORWARD_UNC_PATH_START}[^\s]+)",
    re.IGNORECASE,
)
_POSIX_SENSITIVE_PATH_RE = re.compile(
    rf"{_POSIX_PATH_BOUNDARY}/{_SENSITIVE_POSIX_ROOT}(?=/|$|[\s,;!?)\]}}])(?:/[^\s]+)*",
    re.IGNORECASE,
)
_POSIX_SINGLE_SEGMENT_PATH_RE = re.compile(
    rf"{_POSIX_PATH_BOUNDARY}/(?!(?:help|status)(?=$|[\s,;!?)\]}}]))"
    r"[^/\s,;!?)\]}]+(?=$|[\s,;!?)\]}])",
    re.IGNORECASE,
)
_CONTROL_AWARE_PATH_RES = (
    _HTTP_URL_RE,
    *_QUOTED_FILE_URI_RES,
    *_PAIRED_FILE_URI_RES,
    _TERMINATED_FILE_URI_RE,
    _FULL_FILE_URI_RE,
    _TRAILING_FILE_URI_RE,
    *_QUOTED_ABSOLUTE_PATH_RES,
    *_PAIRED_ABSOLUTE_PATH_RES,
    _TERMINATED_ABSOLUTE_PATH_RE,
    _TRAILING_ABSOLUTE_PATH_RE,
    _FULL_ABSOLUTE_PATH_RE,
    _WINDOWS_FILE_PATH_WITH_SPACES_RE,
    _POSIX_FILE_PATH_WITH_SPACES_RE,
    _WINDOWS_ABSOLUTE_PATH_RE,
    _POSIX_SENSITIVE_PATH_RE,
    _POSIX_SINGLE_SEGMENT_PATH_RE,
)
_MARKDOWN_PREFIX_RE = re.compile(r"^[#>*_`\-\s]+")


class LocalTitleGenerator(Protocol):
    """Generador sincronico que declara explicitamente que nunca usa red o nube."""

    local_only: bool

    def generate_title(self, first_message: str) -> str: ...


class ConversationTitleService:
    def __init__(
        self,
        generator: LocalTitleGenerator | None = None,
        *,
        max_chars: int = MAX_CONVERSATION_TITLE_CHARS,
    ) -> None:
        if max_chars < 16 or max_chars > MAX_CONVERSATION_TITLE_CHARS:
            raise ValueError("Limite de titulo invalido")
        self._generator = (
            generator if generator is not None and getattr(generator, "local_only", False) is True else None
        )
        self.max_chars = max_chars

    def generate(self, first_message: str) -> str:
        fallback = fallback_title(first_message, max_chars=self.max_chars)
        if self._generator is None:
            return fallback
        try:
            generated = self._generator.generate_title(first_message)
        except Exception:
            return fallback
        normalized = normalize_conversation_title(
            generated,
            max_chars=self.max_chars,
            fallback="",
        )
        return normalized or fallback


def fallback_title(first_message: str, *, max_chars: int = MAX_CONVERSATION_TITLE_CHARS) -> str:
    normalized = normalize_conversation_title(
        first_message,
        max_chars=max_chars,
        fallback=DEFAULT_CONVERSATION_TITLE,
    )
    return normalized or DEFAULT_CONVERSATION_TITLE


def normalize_conversation_title(
    value: object,
    *,
    max_chars: int = MAX_CONVERSATION_TITLE_CHARS,
    fallback: str = "",
) -> str:
    text = _normalize_title_controls(str(value or ""))
    text = redact_sensitive_text(text)
    text = _redact_file_uris(text)
    text = _redact_local_paths_outside_http_urls(text)
    text = " ".join(text.split())
    text = _MARKDOWN_PREFIX_RE.sub("", text).strip()
    if not text:
        return fallback
    if len(text) <= max_chars:
        return text
    clipped = text[: max_chars - 3].rstrip()
    if " " in clipped:
        word_clipped = clipped.rsplit(" ", 1)[0].rstrip()
        if len(word_clipped) >= max_chars // 2:
            clipped = word_clipped
    return f"{clipped}..."


def _redact_file_uris(text: str) -> str:
    for pattern in _QUOTED_FILE_URI_RES:
        text = pattern.sub("[ruta]", text)
    for pattern in _PAIRED_FILE_URI_RES:
        text = pattern.sub("[ruta]", text)
    text = _FULL_FILE_URI_RE.sub("[ruta]", text)
    text = _TERMINATED_FILE_URI_RE.sub("[ruta]", text)
    return _TRAILING_FILE_URI_RE.sub("[ruta]", text)


def _redact_local_paths_outside_http_urls(text: str) -> str:
    redacted: list[str] = []
    cursor = 0
    for match in _HTTP_URL_RE.finditer(text):
        redacted.append(_redact_local_paths(text[cursor : match.start()]))
        redacted.append(match.group(0))
        cursor = match.end()
    redacted.append(_redact_local_paths(text[cursor:]))
    return "".join(redacted)


def _redact_local_paths(text: str) -> str:
    for pattern in _QUOTED_ABSOLUTE_PATH_RES:
        text = pattern.sub("[ruta]", text)
    for pattern in _PAIRED_ABSOLUTE_PATH_RES:
        text = pattern.sub("[ruta]", text)
    text = _FULL_ABSOLUTE_PATH_RE.sub("[ruta]", text)
    text = _TERMINATED_ABSOLUTE_PATH_RE.sub("[ruta]", text)
    text = _TRAILING_ABSOLUTE_PATH_RE.sub("[ruta]", text)
    text = _WINDOWS_FILE_PATH_WITH_SPACES_RE.sub("[ruta]", text)
    text = _POSIX_FILE_PATH_WITH_SPACES_RE.sub("[ruta]", text)
    text = _WINDOWS_ABSOLUTE_PATH_RE.sub("[ruta]", text)
    text = _POSIX_SENSITIVE_PATH_RE.sub("[ruta]", text)
    text = _POSIX_SINGLE_SEGMENT_PATH_RE.sub("[ruta]", text)
    return text


def _normalize_title_controls(value: str) -> str:
    normalized: list[str] = []
    compact: list[str] = []
    compact_to_normalized: list[int] = []
    control_spaces: set[int] = set()
    for char in value:
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category == "Cc":
            if char.isspace():
                control_spaces.add(len(normalized))
                normalized.append(" ")
            continue
        compact_to_normalized.append(len(normalized))
        compact.append(char)
        normalized.append(char)

    if not control_spaces or not compact:
        return "".join(normalized)

    compact_text = "".join(compact)
    if redact_sensitive_text(compact_text) != compact_text:
        return compact_text

    path_ranges: list[tuple[int, int]] = []
    for pattern in _CONTROL_AWARE_PATH_RES:
        for match in pattern.finditer(compact_text):
            start, end = match.span()
            if start == end:
                continue
            path_ranges.append(
                (
                    compact_to_normalized[start],
                    compact_to_normalized[end - 1] + 1,
                )
            )

    protected_spaces = {index for index in control_spaces if any(start < index < end for start, end in path_ranges)}
    return "".join(char for index, char in enumerate(normalized) if index not in protected_spaces)
