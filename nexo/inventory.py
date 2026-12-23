from __future__ import annotations

import ast
import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import md5
from pathlib import Path

from nexo.chunker import ProjectChunker
from nexo.project_context import IMPORTANT_FILES, TEXT_EXTENSIONS, ProjectContextManager
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.storage import atomic_write_json, atomic_write_text

LOGGER = logging.getLogger(__name__)

CODE_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".sql",
    ".go",
    ".java",
    ".rs",
}

ENTRY_POINT_NAMES = {
    "main.py",
    "app.py",
    "server.py",
    "run.py",
    "manage.py",
    "__main__.py",
    "index.js",
    "index.ts",
    "main.ts",
    "main.js",
}

CONFIG_NAMES = {
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "vite.config.ts",
    "vite.config.js",
    "cargo.toml",
    "docker-compose.yml",
    "docker-compose.yaml",
    "dockerfile",
}

# NX-23: techo del primer indexado para monorepos gigantes. El repo real
# ronda las 600 files rastreadas, asi que el default es un margen amplio que no
# afecta al auto-indice ni al gate; el cap solo actua en arboles enormes. Se
# puede ajustar por entorno (NEXO_MAX_INDEX_FILES) o desactivar con 0.
DEFAULT_MAX_INDEX_FILES = 5000

KEY_FOLDERS = {"src", "app", "apps", "packages", "libs", "lib", "tests", "docs", "migrations"}
RELEVANCE_HINTS = ("main", "app", "config", "test", "route", "controller", "service")
LOG_SUFFIXES = {".log", ".out", ".err"}
SENSITIVE_TEMPLATE_MARKERS = ("example", "sample", "template", "dist")
SENSITIVE_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SENSITIVE_EXACT_NAMES = {"user_models.yaml"}


@dataclass
class ChunkReference:
    chunk_id: str
    file_path: str
    start_line: int
    end_line: int
    kind: str
    label: str
    summary: str
    keywords: list[str]
    dependencies: list[str]
    chunk_file: str


@dataclass
class IndexFileEntry:
    path: str
    size_kb: float
    mtime: int
    encoding: str
    score: float
    importance: str
    type: str
    category: str
    summary: str
    keywords: list[str]
    dependencies: list[str]
    chunk_refs: list[ChunkReference] = field(default_factory=list)
    content_hash: str = ""
    # A17 (informe #25): mtime con precision de nanosegundos para que el camino
    # rapido del refresh no reutilice chunks de una edicion dentro del mismo
    # segundo con igual tamano. 0 = entrada persistida antes del campo: se
    # re-hashea una vez y queda poblado.
    mtime_ns: int = 0


@dataclass
class ProjectIndex:
    project_root: str
    project_id: str
    last_indexed: str
    files: list[IndexFileEntry]
    entry_points: list[str]
    configs: list[str]
    key_folders: list[str]
    tests: list[str]
    logs: list[str]
    docs: list[str]
    monorepo_roots: list[str] = field(default_factory=list)
    # NX-23: honestidad de truncacion cuando el arbol supera el cap de indexado.
    index_truncated: bool = False
    total_candidate_files: int = 0

    def by_path(self) -> dict[str, IndexFileEntry]:
        return {entry.path: entry for entry in self.files}


@dataclass(frozen=True)
class InventoryPurgeResult:
    removed_entries: int = 0
    deleted_chunks: int = 0
    redacted_chunks: int = 0
    cleared_embeddings: int = 0


class ProjectInventory:
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        index_file: Path,
        max_file_chars: int,
        max_index_files: int | None = None,
    ) -> None:
        self.project_context = project_context
        self.index_file = index_file
        self.max_file_chars = max_file_chars
        self.max_index_files = self._resolve_max_index_files(max_index_files)
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        # La misma instancia se comparte entre el hilo del turno y el hilo del
        # daemon (modo --daemon --http-port). refresh()/_refresh_partial() hacen
        # read-modify-write sobre self._index y borran/reescriben los resumenes
        # *.md, asi que se serializan con un RLock reentrante (las rutas internas
        # refresh()->_refresh_partial() y build_inventory_report()->refresh()
        # vuelven a tomar el mismo lock en el mismo hilo).
        self._index_lock = threading.RLock()
        # Carga diferida del index.json (PJM#0260): se parsea en el primer
        # acceso, no en el constructor. Un comando de solo-consulta construye
        # el engine sin leer el indice; parsear un index grande aqui anadia
        # ~0.5s de arranque a un flujo que no lo usa. _load_index es
        # idempotente y defensivo (indice corrupto -> index vacio), asi que la
        # primera lectura desde cualquier hilo lo materializa bajo el mismo
        # RLock (ver propiedad _index).
        self.__dict__["_index"] = None
        self._chunker = ProjectChunker()

    @property
    def _index(self) -> ProjectIndex:
        index = self.__dict__["_index"]
        if index is None:
            with self._index_lock:
                index = self.__dict__["_index"]
                if index is None:
                    index = self._load_index()
                    self.__dict__["_index"] = index
        return index

    @_index.setter
    def _index(self, value: ProjectIndex) -> None:
        self.__dict__["_index"] = value

    @staticmethod
    def _resolve_max_index_files(explicit: int | None) -> int | None:
        """Resuelve el cap de indexado. None -> sin cap (deshabilitado).

        Precedencia: argumento explicito (>0) > NEXO_MAX_INDEX_FILES > default.
        Un valor <=0 (por arg o env) deshabilita el cap intencionalmente.
        """
        if explicit is not None:
            return explicit if explicit > 0 else None
        raw = os.getenv("NEXO_MAX_INDEX_FILES", "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                return DEFAULT_MAX_INDEX_FILES
            return value if value > 0 else None
        return DEFAULT_MAX_INDEX_FILES

    @property
    def snapshot(self) -> ProjectIndex:
        with self._index_lock:
            return self._index

    def refresh(
        self,
        force: bool = False,
        paths: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> ProjectIndex:
        with self._index_lock:
            if paths:
                return self._refresh_partial(paths, force=force)
            current_files = self._index.by_path() if not force else {}
            next_entries: list[IndexFileEntry] = []

            # NX-23: recolecta candidatos con stat (barato, sin leer fichero) y,
            # si el arbol supera el cap, preselecciona por relevancia ANTES del
            # read+chunk+hash de _index_file. La preseleccion usa solo
            # nombre+tamano+mtime (_relevance_score), nunca abre el fichero.
            candidates: list[tuple[str, Path, os.stat_result]] = []
            for path in self.project_context.iter_project_paths():
                if not path.is_file() or not self._should_index(path):
                    continue
                relative_path = path.relative_to(self.project_context.profile.root_path).as_posix()
                candidates.append((relative_path, path, path.stat()))

            total_candidate_files = len(candidates)
            index_truncated = False
            if self.max_index_files is not None and total_candidate_files > self.max_index_files:
                index_truncated = True
                candidates.sort(
                    key=lambda item: (
                        -self._relevance_score(item[1], item[2].st_size, int(item[2].st_mtime)),
                        -int(item[2].st_mtime),
                        item[0],
                    )
                )
                candidates = candidates[: self.max_index_files]

            seen_paths: set[str] = {relative_path for relative_path, _, _ in candidates}

            for relative_path, path, stat in candidates:
                cached = current_files.get(relative_path)
                if (
                    cached
                    and cached.mtime_ns == stat.st_mtime_ns
                    and cached.mtime_ns != 0
                    and round(cached.size_kb, 3) == round(stat.st_size / 1024, 3)
                ):
                    next_entries.append(cached)
                    continue
                content_hash = self._file_hash(path)
                if cached and cached.content_hash and cached.content_hash == content_hash:
                    next_entries.append(
                        IndexFileEntry(
                            path=cached.path,
                            size_kb=round(stat.st_size / 1024, 3),
                            mtime=int(stat.st_mtime),
                            encoding=cached.encoding,
                            score=cached.score,
                            importance=cached.importance,
                            type=cached.type,
                            category=cached.category,
                            summary=cached.summary,
                            keywords=cached.keywords,
                            dependencies=cached.dependencies,
                            chunk_refs=cached.chunk_refs,
                            content_hash=content_hash,
                            mtime_ns=stat.st_mtime_ns,
                        )
                    )
                    continue
                if cached:
                    self._delete_chunks(cached.chunk_refs)
                next_entries.append(self._index_file(path, stat, content_hash=content_hash))

            for old_path, old_entry in current_files.items():
                if old_path not in seen_paths:
                    self._delete_chunks(old_entry.chunk_refs)

            next_entries.sort(key=lambda entry: entry.path)
            self._index = ProjectIndex(
                project_root=".",
                project_id=self.project_context.profile.project_id,
                last_indexed=datetime.now().isoformat(timespec="seconds"),
                files=next_entries,
                entry_points=[entry.path for entry in next_entries if entry.category == "entry_point"],
                configs=[entry.path for entry in next_entries if entry.category == "config"],
                key_folders=self._detect_key_folders(),
                tests=[entry.path for entry in next_entries if entry.category == "test"],
                logs=[entry.path for entry in next_entries if entry.category == "log"],
                docs=[entry.path for entry in next_entries if entry.category == "documentation"],
                monorepo_roots=self._detect_monorepo_roots(),
                index_truncated=index_truncated,
                total_candidate_files=total_candidate_files,
            )
            self._cleanup_generated_summaries()
            self._write_folder_summaries()
            self._write_project_summary()
            self._save_index()
            return self._index

    def _refresh_partial(
        self,
        paths: list[str] | tuple[str, ...] | set[str],
        *,
        force: bool = False,
    ) -> ProjectIndex:
        with self._index_lock:
            normalized_paths = {Path(str(raw)).as_posix().lstrip("./") for raw in paths if str(raw).strip()}
            if not normalized_paths:
                return self.refresh(force=force)
            current_files = self._index.by_path()
            next_by_path = dict(current_files)
            for relative_path in normalized_paths:
                target = self.project_context.profile.root_path / relative_path
                cached = current_files.get(relative_path)
                if not target.exists() or not target.is_file() or not self._should_index(target):
                    if cached:
                        self._delete_chunks(cached.chunk_refs)
                        next_by_path.pop(relative_path, None)
                    continue
                stat = target.stat()
                if (
                    cached
                    and not force
                    and cached.mtime_ns == stat.st_mtime_ns
                    and cached.mtime_ns != 0
                    and round(cached.size_kb, 3) == round(stat.st_size / 1024, 3)
                ):
                    continue
                content_hash = self._file_hash(target)
                if cached and cached.content_hash and cached.content_hash == content_hash and not force:
                    next_by_path[relative_path] = IndexFileEntry(
                        path=cached.path,
                        size_kb=round(stat.st_size / 1024, 3),
                        mtime=int(stat.st_mtime),
                        encoding=cached.encoding,
                        score=cached.score,
                        importance=cached.importance,
                        type=cached.type,
                        category=cached.category,
                        summary=cached.summary,
                        keywords=cached.keywords,
                        dependencies=cached.dependencies,
                        chunk_refs=cached.chunk_refs,
                        content_hash=content_hash,
                        mtime_ns=stat.st_mtime_ns,
                    )
                    continue
                if cached:
                    self._delete_chunks(cached.chunk_refs)
                next_by_path[relative_path] = self._index_file(target, stat, content_hash=content_hash)
            self._rebuild_snapshot(sorted(next_by_path.values(), key=lambda entry: entry.path))
            return self._index

    def _rebuild_snapshot(self, next_entries: list[IndexFileEntry]) -> None:
        # El refresh parcial (paths dirigidos) NO recalcula el cap: opera sobre
        # el conjunto ya indexado. Preserva la truncacion del ultimo refresh full
        # para no borrar la senal de honestidad.
        previous = self._index
        self._index = ProjectIndex(
            project_root=".",
            project_id=self.project_context.profile.project_id,
            last_indexed=datetime.now().isoformat(timespec="seconds"),
            files=next_entries,
            entry_points=[entry.path for entry in next_entries if entry.category == "entry_point"],
            configs=[entry.path for entry in next_entries if entry.category == "config"],
            key_folders=self._detect_key_folders(),
            tests=[entry.path for entry in next_entries if entry.category == "test"],
            logs=[entry.path for entry in next_entries if entry.category == "log"],
            docs=[entry.path for entry in next_entries if entry.category == "documentation"],
            monorepo_roots=self._detect_monorepo_roots(),
            index_truncated=previous.index_truncated,
            total_candidate_files=previous.total_candidate_files,
        )
        self._cleanup_generated_summaries()
        self._write_folder_summaries()
        self._write_project_summary()
        self._save_index()

    def build_inventory_report(self) -> str:
        snapshot = self.refresh()
        top_files = sorted(snapshot.files, key=lambda entry: (-entry.score, entry.path))[:12]
        lines = [
            "Mapa del proyecto",
            f"Raiz: {self.project_context.profile.root_path}",
            f"Archivos indexados: {len(snapshot.files)}",
        ]
        if snapshot.index_truncated:
            lines.append(
                f"AVISO: indice PARCIAL — {len(snapshot.files)} de {snapshot.total_candidate_files} "
                f"candidatos (cap={self.max_index_files}); ajusta NEXO_MAX_INDEX_FILES para ampliar."
            )
        lines += [
            f"Entry points: {', '.join(snapshot.entry_points) or 'ninguno'}",
            f"Configs: {', '.join(snapshot.configs) or 'ninguna'}",
            f"Carpetas clave: {', '.join(snapshot.key_folders) or 'ninguna'}",
            "",
            "Archivos mas relevantes:",
        ]
        for entry in top_files:
            lines.append(f"- {entry.path} [{entry.type}/{entry.category}/{entry.importance}] score={entry.score:.2f}")
        return "\n".join(lines)

    def answer_structural_query(self, lowered_query: str) -> str | None:
        snapshot = self.refresh()
        if "entry point" in lowered_query or "entrypoint" in lowered_query:
            return "Entry points detectados:\n" + (
                "\n".join(f"- {path}" for path in snapshot.entry_points) or "- Ninguno"
            )
        if "config" in lowered_query:
            return "Archivos de configuracion detectados:\n" + (
                "\n".join(f"- {path}" for path in snapshot.configs) or "- Ninguno"
            )
        if "test" in lowered_query:
            return "Tests detectados:\n" + ("\n".join(f"- {path}" for path in snapshot.tests[:20]) or "- Ninguno")
        if "document" in lowered_query or "readme" in lowered_query:
            return "Documentacion detectada:\n" + ("\n".join(f"- {path}" for path in snapshot.docs) or "- Ninguna")
        return None

    def load_chunk_content(self, ref: ChunkReference) -> str:
        # Los chunks son cache derivada: un chunk corrupto o ausente degrada a
        # contexto vacio, nunca rompe la recuperacion (RAG).
        chunks_dir = self.project_context.profile.chunks_dir
        chunk_path = self._safe_chunk_path(chunks_dir, ref.chunk_file)
        if chunk_path is None:
            return ""
        with self._index_lock:
            if not chunk_path.exists():
                return ""
            try:
                data = json.loads(chunk_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                LOGGER.warning("Chunk corrupto ignorado en %s: %s", chunk_path.name, exc)
                return ""
        if not isinstance(data, dict):
            return ""
        return str(data.get("content", ""))

    def purge_sensitive_persisted_data(self) -> InventoryPurgeResult:
        """Remove or redact persisted RAG artifacts that may contain secrets.

        This is intentionally conservative: embeddings are derived from chunk
        text and cannot be redacted after the fact, so they are deleted and
        regenerated lazily from sanitized chunks.
        """
        with self._index_lock:
            kept_entries: list[IndexFileEntry] = []
            removed_entries = 0
            deleted_chunks = 0
            redacted_chunks = 0
            referenced_chunk_files: set[str] = set()
            for entry in self._index.files:
                referenced_chunk_files.update(ref.chunk_file for ref in entry.chunk_refs)
                target = self.project_context.profile.root_path / entry.path
                if self._is_sensitive_index_path(target) and not self._is_sanitizable_sensitive_example(target):
                    removed_entries += 1
                    deleted_chunks += self._delete_chunks_count(entry.chunk_refs)
                    continue
                updated_entry, changed_chunks, deleted_corrupt_chunks = self._redact_entry_artifacts(entry)
                redacted_chunks += changed_chunks
                deleted_chunks += deleted_corrupt_chunks
                kept_entries.append(updated_entry)
            orphan_deleted, orphan_redacted = self._purge_unreferenced_chunk_artifacts(referenced_chunk_files)
            deleted_chunks += orphan_deleted
            redacted_chunks += orphan_redacted
            cleared_embeddings = self._clear_embedding_cache()
            if removed_entries or redacted_chunks or cleared_embeddings:
                self._rebuild_snapshot(sorted(kept_entries, key=lambda item: item.path))
            return InventoryPurgeResult(
                removed_entries=removed_entries,
                deleted_chunks=deleted_chunks,
                redacted_chunks=redacted_chunks,
                cleared_embeddings=cleared_embeddings,
            )

    def project_summary_text(self) -> str:
        with self._index_lock:
            project_summary = self.project_context.profile.summaries_dir / "project.md"
            if project_summary.exists():
                try:
                    return project_summary.read_text(encoding="utf-8")
                except OSError as exc:
                    LOGGER.warning("Resumen de proyecto ilegible en %s: %s", project_summary, exc)
        return self.build_inventory_report()

    def folder_summary_texts(self) -> dict[str, str]:
        summaries: dict[str, str] = {}
        with self._index_lock:
            for file in self.project_context.profile.summaries_dir.glob("*.md"):
                if file.name == "project.md":
                    continue
                try:
                    summaries[file.stem] = file.read_text(encoding="utf-8")
                except OSError as exc:
                    LOGGER.warning("Resumen de carpeta ilegible en %s: %s", file, exc)
        return summaries

    def _should_index(self, path: Path) -> bool:
        if self._is_sensitive_index_path(path) and not self._is_sanitizable_sensitive_example(path):
            return False
        if path.suffix.lower() in TEXT_EXTENSIONS:
            return True
        return path.name in IMPORTANT_FILES or path.name.lower() in CONFIG_NAMES

    def _index_file(self, path: Path, stat, *, content_hash: str = "") -> IndexFileEntry:
        relative_path = path.relative_to(self.project_context.profile.root_path).as_posix()
        # Acota la lectura en bytes para no cargar en memoria archivos de texto
        # enormes (.json/.sql/.log...): solo necesitamos hasta max_file_chars
        # caracteres. Usamos 4x para cubrir la peor expansion multibyte; la
        # truncacion final a caracteres sigue siendo la guarda autoritativa.
        max_bytes = max(0, self.max_file_chars) * 4
        read_limit = max_bytes if 0 < max_bytes < stat.st_size else None
        content, detected_encoding = self._read_file_safe(path, max_bytes=read_limit)
        if len(content) > self.max_file_chars:
            content = content[: self.max_file_chars]
        content = self._sanitize_index_content(path, content)

        category = self._categorize(path, content)
        language = self._language_for(path)
        dependencies = self._extract_dependencies(path, content)
        chunk_refs = self._write_chunks(relative_path, path, content, dependencies)
        summary = self._summarize_file(path, category, chunk_refs, dependencies, content)
        keywords = self._keywords_from(relative_path, summary, dependencies, chunk_refs)
        score = self._relevance_score(path, stat.st_size, int(stat.st_mtime))
        importance = self._importance_for(category, score)
        return IndexFileEntry(
            path=relative_path,
            size_kb=round(stat.st_size / 1024, 3),
            mtime=int(stat.st_mtime),
            encoding=detected_encoding,
            score=round(score, 2),
            importance=importance,
            type=language,
            category=category,
            summary=summary,
            keywords=keywords,
            dependencies=dependencies,
            chunk_refs=chunk_refs,
            content_hash=content_hash or self._file_hash(path),
            mtime_ns=stat.st_mtime_ns,
        )

    def _categorize(self, path: Path, content: str) -> str:
        lowered_path = path.as_posix().lower()
        if (
            any(part.lower() == "tests" for part in path.parts)
            or path.name.startswith("test_")
            or path.name.endswith("_test.py")
        ):
            return "test"
        if path.name.lower() in ENTRY_POINT_NAMES or re.search(r"if __name__ == ['\"]__main__['\"]", content):
            return "entry_point"
        if path.name.lower() in CONFIG_NAMES or path.name.startswith(".env"):
            return "config"
        if path.suffix.lower() in LOG_SUFFIXES or "log" in lowered_path:
            return "log"
        if path.suffix.lower() == ".md":
            return "documentation"
        if "error" in path.name.lower() or "trace" in path.name.lower():
            return "error_artifact"
        return "source"

    def _language_for(self, path: Path) -> str:
        return {
            ".py": "python",
            ".js": "javascript",
            ".jsx": "javascript",
            ".ts": "typescript",
            ".tsx": "typescript",
            ".json": "json",
            ".md": "markdown",
            ".toml": "toml",
            ".yaml": "yaml",
            ".yml": "yaml",
            ".ps1": "powershell",
            ".sh": "shell",
            ".sql": "sql",
            ".go": "go",
            ".java": "java",
            ".rs": "rust",
        }.get(path.suffix.lower(), "text")

    def _relevance_score(self, path: Path, size_bytes: int, mtime: int) -> float:
        score = 0.0
        if path.suffix.lower() in CODE_EXTENSIONS:
            score += 0.40
        haystack = path.as_posix().lower()
        if any(hint in haystack for hint in RELEVANCE_HINTS):
            score += 0.30
        if size_bytes > 2 * 1024 * 1024:
            score -= 0.60
        elif size_bytes > 500 * 1024:
            score -= 0.30
        if datetime.fromtimestamp(mtime) >= datetime.now() - timedelta(days=7):
            score += 0.20
        return max(0.0, min(1.0, score))

    def _extract_dependencies(self, path: Path, content: str) -> list[str]:
        if path.suffix.lower() == ".py":
            return self._python_dependencies(content)
        if path.name.lower() == "package.json":
            return self._package_dependencies(content)
        if path.suffix.lower() in {".js", ".jsx", ".ts", ".tsx"}:
            return self._js_dependencies(content)
        return []

    def _python_dependencies(self, content: str) -> list[str]:
        deps: list[str] = []
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return deps
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                deps.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                deps.append(node.module)
        return sorted(set(deps))

    def _package_dependencies(self, content: str) -> list[str]:
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, dict):
            return []
        deps: list[str] = []
        for section in ("dependencies", "devDependencies", "peerDependencies"):
            raw_section = data.get(section)
            if isinstance(raw_section, dict):
                deps.extend(str(key) for key in raw_section)
        return sorted(set(deps))

    def _js_dependencies(self, content: str) -> list[str]:
        matches = re.findall(r"(?:from|require\()\s*['\"]([^'\"]+)['\"]", content)
        return sorted(set(matches))

    def _write_chunks(
        self,
        relative_path: str,
        path: Path,
        content: str,
        dependencies: list[str],
    ) -> list[ChunkReference]:
        refs: list[ChunkReference] = []
        chunk_specs = self._chunker.chunk(path=path, content=content, dependencies=dependencies)
        for spec in chunk_specs:
            raw_id = f"{relative_path}:{spec.start_line}:{spec.end_line}:{spec.label}"
            chunk_id = md5(raw_id.encode("utf-8")).hexdigest()
            chunk_file = f"{chunk_id}.json"
            payload = {
                "file_path": relative_path,
                "start_line": spec.start_line,
                "end_line": spec.end_line,
                "kind": spec.kind,
                "label": spec.label,
                "summary": spec.summary,
                "dependencies": list(spec.dependencies),
                "keywords": list(spec.keywords),
                "content": spec.content,
                # Metadata estructural (chunking por metodo). Aditivo: los
                # lectores antiguos ignoran claves desconocidas.
                "qualified_name": spec.qualified_name,
                "signature": spec.signature,
                "parent": spec.parent,
            }
            atomic_write_json(self.project_context.profile.chunks_dir / chunk_file, payload)
            refs.append(
                ChunkReference(
                    chunk_id=chunk_id,
                    file_path=relative_path,
                    start_line=spec.start_line,
                    end_line=spec.end_line,
                    kind=spec.kind,
                    label=spec.label,
                    summary=spec.summary,
                    keywords=list(spec.keywords),
                    dependencies=list(spec.dependencies),
                    chunk_file=chunk_file,
                )
            )
        return refs

    def _summarize_file(
        self,
        path: Path,
        category: str,
        chunk_refs: list[ChunkReference],
        dependencies: list[str],
        content: str,
    ) -> str:
        symbols = ", ".join(ref.label for ref in chunk_refs[:3]) or "sin bloques destacados"
        dep_text = ", ".join(dependencies[:5]) or "sin dependencias detectadas"
        line_count = max(1, len(content.splitlines()))
        return f"{category} {path.name}. Bloques: {symbols}. Dependencias: {dep_text}. Lineas analizadas: {line_count}."

    def _keywords_from(
        self,
        primary_text: str,
        secondary_text: str,
        dependencies: list[str],
        chunk_refs: list[ChunkReference],
    ) -> list[str]:
        joined = "\n".join(
            [
                primary_text,
                secondary_text,
                " ".join(dependencies),
                " ".join(ref.label for ref in chunk_refs[:6]),
            ]
        )
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_./-]{1,40}", joined.lower())
        filtered: dict[str, int] = {}
        for token in tokens:
            token = token.strip("./-")
            if len(token) <= 2:
                continue
            filtered[token] = filtered.get(token, 0) + 1
        return [token for token, _ in sorted(filtered.items(), key=lambda item: item[1], reverse=True)[:30]]

    def _write_project_summary(self) -> None:
        snapshot = self._index
        top_files = sorted(snapshot.files, key=lambda entry: (-entry.score, entry.path))[:8]
        body = [
            f"# Proyecto {self.project_context.profile.project_name}",
            "",
            f"- Raiz: {self.project_context.profile.root_path}",
            f"- Archivos indexados: {len(snapshot.files)}"
            + (
                f" (PARCIAL: {len(snapshot.files)}/{snapshot.total_candidate_files}, cap={self.max_index_files})"
                if snapshot.index_truncated
                else ""
            ),
            f"- Entry points: {len(snapshot.entry_points)}",
            f"- Configs: {len(snapshot.configs)}",
            f"- Tests: {len(snapshot.tests)}",
            f"- Logs: {len(snapshot.logs)}",
            "",
            "## Archivos clave",
        ]
        body.extend(
            f"- {entry.path} [{entry.category}/{entry.importance}] score={entry.score:.2f}" for entry in top_files
        )
        atomic_write_text(self.project_context.profile.summaries_dir / "project.md", "\n".join(body))

    def _write_folder_summaries(self) -> None:
        folder_map: dict[str, list[IndexFileEntry]] = {}
        for entry in self._index.files:
            folder = Path(entry.path).parent.as_posix()
            if folder in {"", "."}:
                folder = "root"
            folder_map.setdefault(folder, []).append(entry)

        for folder, entries in folder_map.items():
            safe_name = folder.replace("/", "__")
            summary_path = self.project_context.profile.summaries_dir / f"{safe_name}.md"
            top_entries = sorted(entries, key=lambda item: (-item.score, item.path))[:6]
            body = [f"# Carpeta {folder}", "", f"- Archivos: {len(entries)}", "", "## Destacados"]
            body.extend(
                f"- {entry.path} [{entry.category}/{entry.importance}] score={entry.score:.2f}" for entry in top_entries
            )
            atomic_write_text(summary_path, "\n".join(body))

    def _cleanup_generated_summaries(self) -> None:
        for summary_file in self.project_context.profile.summaries_dir.glob("*.md"):
            try:
                summary_file.unlink()
            except FileNotFoundError:
                continue

    def _detect_key_folders(self) -> list[str]:
        seen: list[str] = []
        for path in self.project_context.iter_project_paths():
            if not path.is_dir():
                continue
            relative = path.relative_to(self.project_context.profile.root_path).as_posix()
            if path.name.lower() in KEY_FOLDERS:
                seen.append(relative)
        return sorted(set(seen))

    def _detect_monorepo_roots(self) -> list[str]:
        roots: list[str] = []
        for folder in ("apps", "packages", "libs"):
            base = self.project_context.profile.root_path / folder
            if not base.is_dir():
                continue
            for child in base.iterdir():
                if child.is_dir() and any(
                    (child / marker).exists()
                    for marker in ("package.json", "pyproject.toml", "Cargo.toml", "README.md")
                ):
                    roots.append(child.relative_to(self.project_context.profile.root_path).as_posix())
        return sorted(set(roots))

    @staticmethod
    def _file_hash(path: Path) -> str:
        digest = md5()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 128), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _save_index(self) -> None:
        payload = {
            "project_root": self._index.project_root,
            "project_id": self._index.project_id,
            "last_indexed": self._index.last_indexed,
            "files": [
                {
                    **asdict(entry),
                    "chunk_refs": [asdict(ref) for ref in entry.chunk_refs],
                }
                for entry in self._index.files
            ],
            "entry_points": self._index.entry_points,
            "configs": self._index.configs,
            "key_folders": self._index.key_folders,
            "tests": self._index.tests,
            "logs": self._index.logs,
            "docs": self._index.docs,
            "monorepo_roots": self._index.monorepo_roots,
            "index_truncated": self._index.index_truncated,
            "total_candidate_files": self._index.total_candidate_files,
        }
        atomic_write_json(self.index_file, payload)

    def _empty_index(self) -> ProjectIndex:
        return ProjectIndex(
            project_root=".",
            project_id=self.project_context.profile.project_id,
            last_indexed="",
            files=[],
            entry_points=[],
            configs=[],
            key_folders=[],
            tests=[],
            logs=[],
            docs=[],
        )

    def _load_index(self) -> ProjectIndex:
        # El index.json es cache derivada: si esta corrupto o con esquema
        # desfasado, se degrada a un index vacio (se reconstruye en el siguiente
        # refresh) en vez de romper el arranque del motor.
        if not self.index_file.exists():
            return self._empty_index()
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            LOGGER.warning("Indice de proyecto corrupto ignorado en %s: %s", self.index_file, exc)
            return self._empty_index()
        if not isinstance(data, dict):
            LOGGER.warning("Indice de proyecto invalido ignorado en %s", self.index_file)
            return self._empty_index()
        files: list[IndexFileEntry] = []
        for entry in data.get("files", []):
            try:
                files.append(self._entry_from_dict(entry))
            except (TypeError, KeyError, ValueError) as exc:
                LOGGER.warning("Entrada de indice corrupta ignorada en %s: %s", self.index_file, exc)
                continue
        return ProjectIndex(
            project_root=str(data.get("project_root", ".")),
            project_id=str(data.get("project_id", self.project_context.profile.project_id)),
            last_indexed=str(data.get("last_indexed", "")),
            files=files,
            entry_points=list(data.get("entry_points", [])),
            configs=list(data.get("configs", [])),
            key_folders=list(data.get("key_folders", [])),
            tests=list(data.get("tests", [])),
            logs=list(data.get("logs", [])),
            docs=list(data.get("docs", [])),
            monorepo_roots=list(data.get("monorepo_roots", [])),
            index_truncated=bool(data.get("index_truncated", False)),
            total_candidate_files=int(data.get("total_candidate_files", 0) or 0),
        )

    @staticmethod
    def _entry_from_dict(entry: dict) -> IndexFileEntry:
        return IndexFileEntry(
            path=str(entry["path"]),
            size_kb=float(entry.get("size_kb", 0)),
            mtime=int(entry.get("mtime", 0)),
            encoding=str(entry.get("encoding", "utf-8")),
            score=float(entry.get("score", 0)),
            importance=str(entry.get("importance", "supporting")),
            type=str(entry.get("type", "text")),
            category=str(entry.get("category", "source")),
            summary=str(entry.get("summary", "")),
            keywords=list(entry.get("keywords", [])),
            dependencies=list(entry.get("dependencies", [])),
            chunk_refs=[ProjectInventory._chunk_ref_from_dict(chunk) for chunk in entry.get("chunk_refs", [])],
            content_hash=str(entry.get("content_hash", "")),
            mtime_ns=int(entry.get("mtime_ns", 0) or 0),
        )

    @staticmethod
    def _chunk_ref_from_dict(chunk: dict) -> ChunkReference:
        # Construido con .get() explicito (no **chunk) para tolerar claves
        # extra/renombradas tras una migracion de esquema sin lanzar TypeError.
        return ChunkReference(
            chunk_id=str(chunk["chunk_id"]),
            file_path=str(chunk.get("file_path", "")),
            start_line=int(chunk.get("start_line", 0)),
            end_line=int(chunk.get("end_line", 0)),
            kind=str(chunk.get("kind", "")),
            label=str(chunk.get("label", "")),
            summary=str(chunk.get("summary", "")),
            keywords=list(chunk.get("keywords", [])),
            dependencies=list(chunk.get("dependencies", [])),
            chunk_file=str(chunk["chunk_file"]),
        )

    def _delete_chunks(self, refs: list[ChunkReference]) -> None:
        chunks_dir = self.project_context.profile.chunks_dir
        for ref in refs:
            chunk_path = self._safe_chunk_path(chunks_dir, ref.chunk_file)
            if chunk_path is None or not chunk_path.exists():
                continue
            try:
                chunk_path.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                LOGGER.warning("Chunk obsoleto no se pudo borrar en %s: %s", chunk_path.name, exc)
                continue

    def _delete_chunks_count(self, refs: list[ChunkReference]) -> int:
        deleted = 0
        chunks_dir = self.project_context.profile.chunks_dir
        for ref in refs:
            chunk_path = self._safe_chunk_path(chunks_dir, ref.chunk_file)
            if chunk_path is None or not chunk_path.exists():
                continue
            try:
                chunk_path.unlink()
                deleted += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                LOGGER.warning("Chunk sensible no se pudo borrar en %s: %s", chunk_path.name, exc)
        return deleted

    def _redact_entry_artifacts(self, entry: IndexFileEntry) -> tuple[IndexFileEntry, int, int]:
        updated_refs: list[ChunkReference] = []
        changed_chunks = 0
        deleted_chunks = 0
        for ref in entry.chunk_refs:
            updated_ref, changed, deleted = self._redact_chunk_artifact(ref)
            updated_refs.append(updated_ref)
            if changed:
                changed_chunks += 1
            if deleted:
                deleted_chunks += 1
        updated_entry = replace(
            entry,
            summary=redact_sensitive_text(entry.summary),
            keywords=[redact_sensitive_text(item) for item in entry.keywords],
            dependencies=[redact_sensitive_text(item) for item in entry.dependencies],
            chunk_refs=updated_refs,
        )
        return updated_entry, changed_chunks, deleted_chunks

    def _purge_unreferenced_chunk_artifacts(self, referenced_chunk_files: set[str]) -> tuple[int, int]:
        deleted = 0
        redacted = 0
        chunks_dir = self.project_context.profile.chunks_dir
        if not chunks_dir.exists():
            return deleted, redacted
        for chunk_path in chunks_dir.glob("*.json"):
            if chunk_path.name in referenced_chunk_files:
                continue
            try:
                data = json.loads(chunk_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                LOGGER.warning("Chunk huerfano ilegible eliminado en %s: %s", chunk_path.name, exc)
                if self._delete_chunk_file(chunk_path, "huerfano ilegible"):
                    deleted += 1
                continue
            if not isinstance(data, dict):
                if self._delete_chunk_file(chunk_path, "huerfano con esquema invalido"):
                    deleted += 1
                continue
            file_path = str(data.get("file_path", "")).strip()
            target = self.project_context.profile.root_path / file_path
            if (
                file_path
                and self._is_sensitive_index_path(target)
                and not self._is_sanitizable_sensitive_example(target)
            ):
                try:
                    chunk_path.unlink()
                    deleted += 1
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    LOGGER.warning("Chunk huerfano sensible no se pudo borrar en %s: %s", chunk_path.name, exc)
                continue
            redacted_data = self._redacted_chunk_payload(data)
            if redacted_data != data:
                atomic_write_json(chunk_path, redacted_data)
                redacted += 1
        return deleted, redacted

    def _redact_chunk_artifact(self, ref: ChunkReference) -> tuple[ChunkReference, bool, bool]:
        chunks_dir = self.project_context.profile.chunks_dir
        chunk_path = self._safe_chunk_path(chunks_dir, ref.chunk_file)
        redacted_ref = replace(
            ref,
            label=redact_sensitive_text(ref.label),
            summary=redact_sensitive_text(ref.summary),
            keywords=[redact_sensitive_text(item) for item in ref.keywords],
            dependencies=[redact_sensitive_text(item) for item in ref.dependencies],
        )
        if chunk_path is None or not chunk_path.exists():
            return redacted_ref, redacted_ref != ref, False
        try:
            data = json.loads(chunk_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            LOGGER.warning("Chunk sensible corrupto eliminado en %s: %s", ref.chunk_file, exc)
            return redacted_ref, redacted_ref != ref, self._delete_chunk_file(chunk_path, "corrupto referenciado")
        if not isinstance(data, dict):
            return (
                redacted_ref,
                redacted_ref != ref,
                self._delete_chunk_file(chunk_path, "referenciado con esquema invalido"),
            )
        redacted = self._redacted_chunk_payload(data)
        changed = redacted != data or redacted_ref != ref
        if changed:
            atomic_write_json(chunk_path, redacted)
        return redacted_ref, changed, False

    @staticmethod
    def _delete_chunk_file(chunk_path: Path, reason: str) -> bool:
        try:
            chunk_path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            LOGGER.warning("Chunk %s no se pudo eliminar en %s: %s", reason, chunk_path.name, exc)
            return False

    @staticmethod
    def _redacted_chunk_payload(data: dict[str, object]) -> dict[str, object]:
        redacted = dict(data)
        for key in ("content", "label", "summary"):
            redacted[key] = redact_sensitive_text(redacted.get(key, ""))
        redacted["keywords"] = ProjectInventory._redact_list_value(redacted.get("keywords", []))
        redacted["dependencies"] = ProjectInventory._redact_list_value(redacted.get("dependencies", []))
        return redacted

    @staticmethod
    def _redact_list_value(value: object) -> list[str]:
        if not isinstance(value, list | tuple | set):
            return []
        return [redact_sensitive_text(item) for item in value]

    def _clear_embedding_cache(self) -> int:
        cleared = 0
        embeddings_dir = self.project_context.profile.embeddings_dir
        for file in embeddings_dir.glob("*.json"):
            try:
                file.unlink()
                cleared += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                LOGGER.warning("Embedding derivado no se pudo borrar en %s: %s", file.name, exc)
        return cleared

    def _sanitize_index_content(self, path: Path, content: str) -> str:
        if self._is_sensitive_index_path(path) or self._is_sanitizable_sensitive_example(path):
            return redact_sensitive_text(content)
        return redact_sensitive_text(content)

    def _is_sensitive_index_path(self, path: Path) -> bool:
        try:
            logical = path.relative_to(self.project_context.profile.root_path).as_posix()
        except ValueError:
            return True
        name = path.name.lower()
        if name in SENSITIVE_EXACT_NAMES or name.endswith(SENSITIVE_FILE_SUFFIXES):
            return True
        if ProjectRiskPolicy.is_sensitive_path(logical):
            return True
        try:
            root = self.project_context.profile.root_path.resolve()
            resolved = path.resolve(strict=False)
        except OSError:
            return True
        try:
            resolved_relative = resolved.relative_to(root).as_posix()
        except ValueError:
            return True
        resolved_name = resolved.name.lower()
        if resolved_name in SENSITIVE_EXACT_NAMES or resolved_name.endswith(SENSITIVE_FILE_SUFFIXES):
            return True
        return ProjectRiskPolicy.is_sensitive_path(resolved_relative)

    @staticmethod
    def _is_sanitizable_sensitive_example(path: Path) -> bool:
        name = path.name.lower()
        return name.startswith(".env.") and any(marker in name for marker in SENSITIVE_TEMPLATE_MARKERS)

    @staticmethod
    def _safe_chunk_path(chunks_dir: Path, chunk_file: str) -> Path | None:
        """Devuelve la ruta del chunk solo si queda contenida en chunks_dir.

        Defensa en profundidad: chunk_file proviene del index.json persistido;
        un index manipulado/derivado no debe poder redirigir lecturas o borrados
        fuera del directorio de chunks. Devuelve None si la ruta se escapa.
        """
        try:
            candidate = (chunks_dir / chunk_file).resolve()
            base = chunks_dir.resolve()
        except OSError:
            return None
        if candidate == base or base not in candidate.parents:
            return None
        return candidate

    @staticmethod
    def _read_file_safe(path: Path, *, max_bytes: int | None = None) -> tuple[str, str]:
        if max_bytes is None:
            raw = path.read_bytes()
        else:
            with path.open("rb") as handle:
                raw = handle.read(max_bytes)
        try:
            return raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            try:
                return raw.decode("cp1252"), "cp1252"
            except UnicodeDecodeError:
                return raw.decode("utf-8", errors="replace"), "utf-8-replace"

    @staticmethod
    def _importance_for(category: str, score: float) -> str:
        if category in {"entry_point", "config"} or score >= 0.75:
            return "critical"
        if category in {"source", "documentation", "test"} or score >= 0.45:
            return "important"
        if score >= 0.20 or category in {"log", "error_artifact"}:
            return "supporting"
        return "accessory"
