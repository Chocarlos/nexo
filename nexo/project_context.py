from __future__ import annotations

import errno
import fnmatch
import functools
import hashlib
import logging
import os
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.data_paths import adopt_legacy_data_dir_name
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from nexo.conversation_scope import ConversationScope

try:
    import pathspec
except ModuleNotFoundError:  # pragma: no cover - opcional
    pathspec = None


TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".txt",
    ".ini",
    ".cfg",
    ".env",
    ".html",
    ".css",
    ".scss",
    ".sql",
    ".sh",
    ".ps1",
    ".bat",
    ".xml",
    ".go",
    ".java",
    ".rs",
}

IMPORTANT_FILES = [
    "README.md",
    "requirements.txt",
    "pyproject.toml",
    "package.json",
    "tsconfig.json",
    ".env.example",
    "docker-compose.yml",
    "Dockerfile",
    "Cargo.toml",
]

DEFAULT_IGNORED_DIRS = {
    ".chatbot_data",
    ".nexo_data",
    ".codex",
    ".git",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".test_tmp",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "env",
    "node_modules",
    "venv",
}

# Copias de seguridad de dependencias o carpetas completas (p. ej. node_modules.old-123
# tras un npm ci fallido): sin patron de exclusion saturaban el cap del inventario y
# desplazaban el codigo real del indice por mtime mas reciente (NEXO-jy3).
DEFAULT_IGNORED_DIR_GLOBS = (
    "node_modules.*",
    "*.bak",
    "*.bak-*",
    "*.old",
    "*.old-*",
    "*-backup",
    "*-backup-*",
    "*-old",
    "*-old-*",
)

DEFAULT_MAX_SCAN_DEPTH = 8
DEFAULT_CONTEXT_READ_CHARS = 6000
MAX_CONTEXT_READ_CHARS = 200_000
# NX-06: cap por-archivo de read_many_files, nombrado en una sola fuente (antes
# literal 2500 duplicado en tools.py y agent_action_reading.py).
READ_MANY_PER_FILE_CHARS = 2500


@dataclass(frozen=True)
class ProjectProfile:
    root_path: Path
    project_id: str
    project_name: str
    data_dir: Path
    state_file: Path
    index_file: Path
    log_file: Path
    chunks_dir: Path
    embeddings_dir: Path
    models_dir: Path
    summaries_dir: Path
    artifacts_dir: Path
    memory_file: Path
    reflections_file: Path
    workflow_file: Path
    dream_file: Path
    meta_reflection_file: Path
    is_project: bool = True
    conversation_id: str | None = None
    working_directories: tuple[Path, ...] = ()


class ProjectContextManager:
    def __init__(
        self,
        workspace_path: Path,
        data_dir_name: str,
        *,
        ignored_dirs: set[str] | None = None,
        max_scan_depth: int = DEFAULT_MAX_SCAN_DEPTH,
        data_dir_override: Path | None = None,
        project_id_override: str | None = None,
        project_name_override: str | None = None,
        discover_project_root: bool = True,
        is_project: bool = True,
        conversation_id: str | None = None,
        working_directories: tuple[Path, ...] = (),
    ) -> None:
        self.workspace_path = workspace_path.resolve()
        self.root_path = self._discover_root(self.workspace_path) if discover_project_root else self.workspace_path
        self.ignored_dirs = set(ignored_dirs or DEFAULT_IGNORED_DIRS)
        self.max_scan_depth = max_scan_depth

        absolute_root = self.root_path.absolute()
        project_id = project_id_override or hashlib.md5(str(absolute_root).encode("utf-8")).hexdigest()
        project_name = project_name_override or self.root_path.name or "project"
        data_dir = (
            data_dir_override.resolve()
            if data_dir_override is not None
            else self.root_path / adopt_legacy_data_dir_name(self.root_path, data_dir_name) / project_id
        )
        chunks_dir = data_dir / "chunks"
        embeddings_dir = data_dir / "embeddings"
        models_dir = data_dir / "models"
        summaries_dir = data_dir / "summaries"
        artifacts_dir = data_dir / "artifacts"

        self.profile = ProjectProfile(
            root_path=self.root_path,
            project_id=project_id,
            project_name=project_name,
            data_dir=data_dir,
            state_file=data_dir / "state.json",
            index_file=data_dir / "index.json",
            log_file=data_dir / "activity.log",
            chunks_dir=chunks_dir,
            embeddings_dir=embeddings_dir,
            models_dir=models_dir,
            summaries_dir=summaries_dir,
            artifacts_dir=artifacts_dir,
            memory_file=data_dir / "memory.jsonl",
            reflections_file=data_dir / "reflections.jsonl",
            workflow_file=artifacts_dir / "workflow_trace.jsonl",
            dream_file=data_dir / "dream_state.md",
            meta_reflection_file=data_dir / "meta_reflection.json",
            is_project=is_project,
            conversation_id=conversation_id,
            working_directories=tuple(path.resolve() for path in working_directories),
        )
        for path in (data_dir, chunks_dir, embeddings_dir, models_dir, summaries_dir, artifacts_dir):
            try:
                path.mkdir(parents=True, exist_ok=True)
            except FileNotFoundError as exc:
                winerror = getattr(exc, "winerror", None)
                if os.name == "nt" and (winerror == 206 or (winerror == 3 and len(str(path)) >= 248)):
                    raise OSError(
                        errno.ENAMETOOLONG,
                        f"La ruta de datos del proyecto supera el limite de Windows ({len(str(path))} caracteres); habilita LongPathsEnabled o usa una ruta mas corta",
                        str(path),
                    ) from exc
                raise

    @classmethod
    def from_project_path(
        cls,
        project_path: Path,
        data_dir_name: str,
        *,
        ignored_dirs: set[str] | None = None,
        max_scan_depth: int = DEFAULT_MAX_SCAN_DEPTH,
    ) -> ProjectContextManager:
        return cls(
            project_path,
            data_dir_name,
            ignored_dirs=ignored_dirs,
            max_scan_depth=max_scan_depth,
        )

    @classmethod
    def from_conversation_scope(
        cls,
        scope: ConversationScope,
        data_dir: Path,
        data_dir_name: str,
        *,
        ignored_dirs: set[str] | None = None,
        max_scan_depth: int = DEFAULT_MAX_SCAN_DEPTH,
    ) -> ProjectContextManager:
        project_root = scope.primary_working_directory if scope.has_project else None
        is_project = bool(project_root and project_root.is_dir())
        technical_root = project_root if is_project and project_root is not None else scope.scratch_directory
        project_id = scope.project_id if is_project else f"conversation-{scope.conversation_id}"
        project_name = project_root.name if is_project and project_root is not None else "Sin proyecto"
        return cls(
            technical_root,
            data_dir_name,
            ignored_dirs=ignored_dirs,
            max_scan_depth=max_scan_depth,
            data_dir_override=data_dir,
            project_id_override=project_id,
            project_name_override=project_name,
            # The conversation explicitly chose this folder. Discovering an
            # ancestor Git root would index content outside its project scope.
            discover_project_root=False,
            is_project=is_project,
            conversation_id=scope.conversation_id,
            working_directories=scope.active_working_directories,
        )

    def resolve_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path.strip().strip('"'))
        if not candidate.is_absolute():
            candidate = (self.root_path / candidate).resolve()
        else:
            candidate = candidate.resolve()

        try:
            candidate.relative_to(self.root_path)
        except ValueError as exc:
            raise ValueError("La ruta debe permanecer dentro del proyecto activo.") from exc
        return candidate

    def resolve_open_target(self, raw_path: str) -> Path:
        return self.resolve_path(raw_path)

    def read_text_file(self, raw_path: str, max_chars: int) -> tuple[Path, str]:
        target = self.resolve_path(raw_path)
        if not target.is_file():
            raise FileNotFoundError(f"No existe el archivo: {target}")
        max_chars = _clamp_read_chars(max_chars)
        relative_path = target.relative_to(self.root_path).as_posix()
        is_sensitive_path = ProjectRiskPolicy.is_sensitive_path(relative_path)
        if (
            not is_sensitive_path
            and target.suffix.lower() not in TEXT_EXTENSIONS
            and target.name not in IMPORTANT_FILES
        ):
            raise ValueError("El tipo de archivo no esta soportado para lectura contextual.")

        with target.open("r", encoding="utf-8", errors="replace") as handle:
            raw_content = handle.read(max_chars + 1)
        content = redact_sensitive_text(raw_content)
        if len(raw_content) > max_chars or len(content) > max_chars:
            content = f"{content[:max_chars]}\n\n[contenido truncado]"
        return target, content

    def list_entries(self, raw_path: str | None, max_entries: int = 60) -> tuple[Path, list[str]]:
        base_path = self.root_path if not raw_path else self.resolve_path(raw_path)
        if not base_path.exists():
            raise FileNotFoundError(f"No existe la ruta: {base_path}")
        if base_path.is_file():
            return base_path, [base_path.name]

        gitignore_spec = _load_gitignore_spec(self.root_path)
        gitignore_patterns = [] if gitignore_spec else _load_gitignore_patterns(self.root_path)
        entries: list[str] = []
        for entry in sorted(base_path.iterdir(), key=lambda item: (item.is_file(), item.name.lower()))[:max_entries]:
            if self._is_ignored_path(entry, gitignore_spec=gitignore_spec, gitignore_patterns=gitignore_patterns):
                continue
            marker = "[D]" if entry.is_dir() else "[F]"
            entries.append(f"{marker} {entry.name}")
        return base_path, entries

    def tail_text_file(self, raw_path: str, lines: int, max_chars: int) -> tuple[Path, str]:
        target, content = self.read_text_file(raw_path, max_chars=max_chars * 3)
        all_lines = content.splitlines()
        excerpt = "\n".join(all_lines[-lines:])
        if len(excerpt) > max_chars:
            excerpt = f"{excerpt[-max_chars:]}\n[contenido truncado]"
        return target, excerpt

    def iter_project_paths(self) -> list[Path]:
        if not self.profile.is_project:
            return []
        candidates: list[Path] = []
        gitignore_spec = _load_gitignore_spec(self.root_path)
        gitignore_patterns = [] if gitignore_spec else _load_gitignore_patterns(self.root_path)
        for current_root, dirnames, filenames in os.walk(self.root_path):
            current_path = Path(current_root)
            try:
                current_relative = current_path.relative_to(self.root_path)
            except ValueError:
                continue
            current_parts = current_relative.parts
            current_depth = len(current_parts)
            if current_parts and current_depth > self.max_scan_depth:
                dirnames[:] = []
                continue

            kept_dirs: list[str] = []
            for dirname in list(dirnames):
                candidate = current_path / dirname
                if self._is_ignored_path(
                    candidate, gitignore_spec=gitignore_spec, gitignore_patterns=gitignore_patterns
                ):
                    continue
                try:
                    relative = candidate.relative_to(self.root_path)
                except ValueError:
                    continue
                if len(relative.parts) > self.max_scan_depth:
                    continue
                kept_dirs.append(dirname)
                candidates.append(candidate)
            dirnames[:] = kept_dirs

            for filename in filenames:
                candidate = current_path / filename
                if self._is_ignored_path(
                    candidate, gitignore_spec=gitignore_spec, gitignore_patterns=gitignore_patterns
                ):
                    continue
                try:
                    relative = candidate.relative_to(self.root_path)
                except ValueError:
                    continue
                if not relative.parts or len(relative.parts) > self.max_scan_depth:
                    continue
                candidates.append(candidate)
        return sorted(candidates)

    def _is_ignored_path(
        self,
        path: Path,
        *,
        gitignore_spec,
        gitignore_patterns: list[str],
    ) -> bool:
        try:
            relative = path.relative_to(self.root_path)
        except ValueError:
            return True
        if not relative.parts:
            return False
        if any(part in self.ignored_dirs for part in relative.parts):
            return True
        if any(fnmatch.fnmatch(part, glob) for part in relative.parts for glob in DEFAULT_IGNORED_DIR_GLOBS):
            return True
        relative_posix = relative.as_posix()
        if gitignore_spec is not None and gitignore_spec.match_file(relative_posix):
            return True
        return _matches_gitignore_patterns(relative_posix, gitignore_patterns, is_dir=path.is_dir())

    def build_project_overview(self, max_files: int = 250) -> str:
        if not self.profile.is_project:
            statuses = [
                f"- {path} ({'disponible' if path.is_dir() else 'no disponible'})"
                for path in self.profile.working_directories
            ]
            detail = "\n".join(statuses) if statuses else "- ninguna"
            return "Conversacion sin proyecto activo.\nCarpetas de trabajo:\n" + detail
        top_level: list[str] = []
        extension_counts: dict[str, int] = {}
        important_found: list[str] = []
        files_seen = 0

        for item in sorted(self.root_path.iterdir(), key=lambda entry: (entry.is_file(), entry.name.lower())):
            if item.name in self.ignored_dirs:
                continue
            marker = "dir" if item.is_dir() else "file"
            top_level.append(f"- {item.name} ({marker})")

        for important in IMPORTANT_FILES:
            candidate = self.root_path / important
            if candidate.exists():
                important_found.append(important)

        for path in self.iter_project_paths():
            if not path.is_file():
                continue
            extension = path.suffix.lower() or "<sin_extension>"
            extension_counts[extension] = extension_counts.get(extension, 0) + 1
            files_seen += 1
            if files_seen >= max_files:
                break

        top_extensions = (
            "\n".join(
                f"- {extension}: {total}"
                for extension, total in sorted(extension_counts.items(), key=lambda item: item[1], reverse=True)[:8]
            )
            or "- Sin extensiones relevantes detectadas"
        )

        important_files_text = "\n".join(f"- {name}" for name in important_found) or "- Ninguno"
        top_level_text = "\n".join(top_level[:20]) or "- Proyecto vacio"

        return (
            f"Resumen del proyecto '{self.profile.project_name}'\n"
            f"Ruta raiz: {self.root_path}\n\n"
            f"Archivos importantes detectados:\n{important_files_text}\n\n"
            f"Estructura de primer nivel:\n{top_level_text}\n\n"
            f"Conteo aproximado por extension:\n{top_extensions}"
        )

    @staticmethod
    def _discover_root(start_path: Path) -> Path:
        current = start_path
        if current.is_file():
            current = current.parent
        for candidate in [current, *current.parents]:
            marker = candidate / ".git"
            # A local empty marker is supported by isolated test/workspace
            # fixtures. Empty ancestor markers (for example /tmp/.git in a
            # sandbox) must never absorb an unrelated explicit project.
            if marker.exists() and (candidate == current or _is_valid_git_marker(marker)):
                return candidate
        return current


def _is_valid_git_marker(marker: Path) -> bool:
    if marker.is_file():
        try:
            return marker.read_text(encoding="utf-8", errors="replace").lstrip().startswith("gitdir:")
        except OSError:
            return False
    return marker.is_dir() and (marker / "HEAD").is_file()


def _load_gitignore_patterns(root: Path) -> list[str]:
    gitignore = root / ".gitignore"
    if not gitignore.exists():
        return []
    lines = gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


@functools.lru_cache(maxsize=1)
def _gitignore_pattern_factory() -> str:
    """Devuelve un factory de patrones .gitignore que pathspec no marque deprecado.

    pathspec ha invertido su alias recomendado entre versiones: 0.12.x depreca
    ``"gitignore"`` (GitIgnorePattern) a favor de ``"gitwildmatch"``; otras releases
    deprecan ``"gitwildmatch"`` a favor de ``"gitignore"``. Probamos cada candidato y
    devolvemos el primero que compila sin emitir DeprecationWarning, para no filtrar
    warnings sea cual sea la version de pathspec instalada. La sonda corre una sola
    vez por proceso (cacheada).
    """
    if pathspec is None:  # pragma: no cover - sin pathspec este factory no se invoca
        return "gitwildmatch"
    for factory in ("gitwildmatch", "gitignore"):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                warnings.simplefilter("error", PendingDeprecationWarning)
                pathspec.PathSpec.from_lines(factory, ["*.probe"])
            return factory
        except Exception:
            LOGGER.debug("No se pudo validar el patron gitignore con este alias", exc_info=True)
            continue
    return "gitwildmatch"  # pragma: no cover - ningun alias compilo limpio


def _load_gitignore_spec(root: Path):
    if pathspec is None:
        return None
    patterns = _load_gitignore_patterns(root)
    if not patterns:
        return None
    try:
        return pathspec.PathSpec.from_lines(_gitignore_pattern_factory(), patterns)
    except Exception:  # pragma: no cover - defensivo para instalaciones parciales
        return None


def _matches_gitignore_patterns(relative_path: str, patterns: list[str], *, is_dir: bool) -> bool:
    if not patterns:
        return False
    normalized = relative_path.replace("\\", "/").strip("/")
    if not normalized:
        return False
    basename = Path(normalized).name
    directory_form = f"{normalized}/"
    for raw_pattern in patterns:
        pattern = raw_pattern.replace("\\", "/").strip()
        if not pattern or pattern.startswith("!"):
            continue
        anchored = pattern.startswith("/")
        directory_only = pattern.endswith("/")
        normalized_pattern = pattern.strip("/")
        candidates = [normalized]
        if is_dir:
            candidates.append(directory_form)
        if "/" not in normalized_pattern:
            candidates.append(basename)
            if is_dir:
                candidates.append(f"{basename}/")
        if directory_only and not is_dir:
            continue
        glob_patterns = [normalized_pattern]
        if directory_only:
            glob_patterns.append(f"{normalized_pattern}/")
            glob_patterns.append(f"{normalized_pattern}/**")
        if not anchored:
            glob_patterns.extend(
                [
                    f"**/{normalized_pattern}",
                    f"**/{normalized_pattern}/**" if directory_only else "",
                ]
            )
        for glob_pattern in [item for item in glob_patterns if item]:
            for candidate in candidates:
                if fnmatch.fnmatch(candidate, glob_pattern):
                    return True
    return False


def clamp_read_chars(value: object, *, default: int, maximum: int) -> int:
    """Coacciona un limite de lectura a int y lo acota a [1, maximum].

    NX-06: fuente unica de verdad para las 3 superficies (tools, agent_actions,
    project_context). El cap ES parametrizable a proposito: project_context usa
    MAX_CONTEXT_READ_CHARS (200k) y tools/agent_actions usan max_read_chars (6k);
    unificar el cap cambiaria el presupuesto de lectura.
    """
    try:
        raw = default if value is None else value
        parsed = int(raw) if isinstance(raw, int | float | str) else default
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, maximum))


def _clamp_read_chars(value: object) -> int:
    return clamp_read_chars(value, default=DEFAULT_CONTEXT_READ_CHARS, maximum=MAX_CONTEXT_READ_CHARS)
