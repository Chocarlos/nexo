from __future__ import annotations

import ast
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

from nexo.inventory import ProjectInventory
from nexo.pipeline_types import GatheredFile, PipelineInterpretation
from nexo.project_context import ProjectContextManager
from nexo.router import RouteDecision

FILE_NAME_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:py|js|jsx|ts|tsx|json|md|toml|ya?ml|sql|go|java|rs))")
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{2,}")
PIPELINE_STOPWORDS = {
    "archivo",
    "archivos",
    "arregla",
    "basado",
    "bug",
    "clase",
    "codigo",
    "corrige",
    "crea",
    "crear",
    "depuracion",
    "despues",
    "dime",
    "edita",
    "el",
    "en",
    "este",
    "esta",
    "fix",
    "genera",
    "haz",
    "la",
    "las",
    "linea",
    "lineas",
    "luego",
    "los",
    "modifica",
    "modulo",
    "modulos",
    "nuevo",
    "por",
    "para",
    "repara",
    "repo",
    "revisa",
    "review",
    "ruta",
    "similar",
    "soluciona",
    "stack",
    "trace",
    "un",
    "una",
    "y",
}


@dataclass(frozen=True)
class PathResolver:
    inventory: ProjectInventory
    project_context: ProjectContextManager

    def extract_target_paths(self, route: RouteDecision, query: str) -> tuple[str, ...]:
        paths = [path.replace("\\", "/") for path in FILE_NAME_RE.findall(query)]
        resolved = self.resolve_inventory_paths(
            query,
            limit=4 if route.reason in {"stack_trace_o_error", "fix_request"} else 2,
        )
        if route.reason in {"stack_trace_o_error", "fix_request"}:
            return tuple(dict.fromkeys([*paths[:4], *resolved]))[:4]
        return tuple(dict.fromkeys([*paths[:2], *resolved]))[:2]

    def extract_output_paths(self, query: str) -> tuple[str, ...]:
        lowered = query.lower()
        if any(token in lowered for token in ["crea", "crear", "genera", "generate", "modulo", "módulo", "nuevo"]):
            output_segment = query
            marker_positions = [
                lowered.index(marker) for marker in ["similar a", "basado en", "igual a"] if marker in lowered
            ]
            if marker_positions:
                output_segment = query[: min(marker_positions)]
            matches = [path.replace("\\", "/") for path in FILE_NAME_RE.findall(output_segment)]
            if matches:
                return tuple(dict.fromkeys(matches[:3]))
            inferred = self.infer_output_path(query)
            if inferred:
                return (inferred,)
        return ()

    def extract_reference_paths(self, lowered_query: str, query: str) -> tuple[str, ...]:
        if "similar a" not in lowered_query and "basado en" not in lowered_query:
            return ()
        matches = [path.replace("\\", "/") for path in FILE_NAME_RE.findall(query)]
        if len(matches) <= 1:
            resolved = self.resolve_inventory_paths(query, limit=2)
            return tuple(dict.fromkeys([*matches, *resolved]))[:2]

        resolved = []
        for marker in ["similar a", "basado en", "como", "igual a"]:
            if marker not in lowered_query:
                continue
            tail = query[lowered_query.index(marker) + len(marker) :].strip()
            if tail:
                resolved.extend(self.resolve_inventory_paths(tail, limit=2))
        return tuple(dict.fromkeys([*matches[1:3], *resolved]))[:2]

    def resolve_inventory_paths(
        self,
        text: str,
        *,
        limit: int,
        exclude: set[str] | tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        excluded = {item.replace("\\", "/").lower() for item in exclude}
        scores: dict[str, float] = {}
        files = self.inventory.snapshot.files
        if not files:
            return ()

        explicit_paths = [path.replace("\\", "/").lower() for path in FILE_NAME_RE.findall(text)]
        for entry in files:
            entry_path_lower = entry.path.lower()
            for explicit in explicit_paths:
                if entry_path_lower == explicit or entry_path_lower.endswith(f"/{explicit}"):
                    scores[entry.path] = max(scores.get(entry.path, 0.0), 9.0 + entry.score)

        for token in self.candidate_tokens(text):
            for entry in files:
                match_score = _inventory_match_score(entry.path, entry.keywords, entry.score, token)
                if match_score <= 0:
                    continue
                scores[entry.path] = max(scores.get(entry.path, 0.0), match_score)

        ordered = [
            path
            for path, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))
            if path.lower() not in excluded
        ]
        return tuple(ordered[:limit])

    def dependency_targets(
        self,
        gathered_files: tuple[GatheredFile, ...],
        *,
        limit: int,
        exclude: set[str],
    ) -> tuple[str, ...]:
        module_map = _inventory_module_map(self.inventory)
        resolved: list[str] = []
        for item in gathered_files:
            if not item.path.endswith(".py"):
                continue
            for module_name in _python_imports(item.content):
                target = module_map.get(module_name)
                if not target or target in exclude or target in resolved:
                    continue
                resolved.append(target)
                if len(resolved) >= limit:
                    return tuple(resolved)
        return tuple(resolved)

    def sibling_targets(
        self,
        interpretation: PipelineInterpretation,
        gathered_files: tuple[GatheredFile, ...],
        *,
        exclude: set[str],
    ) -> tuple[str, ...]:
        if interpretation.kind != "generate_module" or interpretation.reference_paths:
            return ()
        if not interpretation.output_paths:
            return ()

        output = interpretation.output_paths[0]
        output_parent = PurePosixPath(output).parent.as_posix()
        if output_parent in {"", "."}:
            output_parent = ""
        siblings = [
            entry
            for entry in self.inventory.snapshot.files
            if PurePosixPath(entry.path).parent.as_posix() == output_parent and entry.path not in exclude
        ]
        if not siblings and gathered_files:
            reference_parent = PurePosixPath(gathered_files[0].path).parent.as_posix()
            siblings = [
                entry
                for entry in self.inventory.snapshot.files
                if PurePosixPath(entry.path).parent.as_posix() == reference_parent and entry.path not in exclude
            ]
        siblings.sort(key=lambda entry: (-entry.score, entry.path))
        return tuple(entry.path for entry in siblings[:2])

    def related_test_targets(
        self,
        interpretation: PipelineInterpretation,
        gathered_files: tuple[GatheredFile, ...],
        *,
        exclude: set[str],
    ) -> tuple[str, ...]:
        resolved: list[str] = []
        candidates = {entry.path: entry for entry in self.inventory.snapshot.files if entry.category == "test"}
        explicit_targets = [*interpretation.target_paths, *interpretation.reference_paths, *interpretation.output_paths]
        for target in explicit_targets:
            for candidate in _test_candidates_for_path(target):
                if candidate not in candidates or candidate in exclude or candidate in resolved:
                    continue
                resolved.append(candidate)
                if len(resolved) >= 2:
                    return tuple(resolved)
        for item in gathered_files:
            for target in _test_candidates_for_path(item.path):
                if target not in candidates or target in exclude or target in resolved:
                    continue
                resolved.append(target)
                if len(resolved) >= 2:
                    return tuple(resolved)
        return tuple(resolved)

    def recent_change_targets(self, *, exclude: set[str]) -> tuple[str, ...]:
        latest = sorted(self.inventory.snapshot.files, key=lambda entry: (-entry.mtime, entry.path))
        resolved: list[str] = []
        for entry in latest:
            if entry.path in exclude:
                continue
            if entry.category in {"documentation"}:
                continue
            resolved.append(entry.path)
            if len(resolved) >= 2:
                break
        return tuple(resolved)

    def infer_output_path(self, query: str) -> str:
        match = re.search(
            r"(?:crea(?:r)?|genera(?:r)?)(?:\s+un)?\s+(?:modulo|m[oó]dulo|archivo)(?:\s+(?:de|del))?\s+([A-Za-z0-9_./\\\-\u00c0-\u017f]+)",
            query,
            flags=re.IGNORECASE,
        )
        if not match:
            return ""
        raw_target = match.group(1).strip().strip(".,:;")
        normalized = self.slugify_path_token(raw_target.replace("\\", "/").strip("/"))
        if not normalized:
            return ""
        if "." not in PurePosixPath(normalized).name:
            normalized = f"{normalized}{self.preferred_code_extension()}"
        return normalized

    @staticmethod
    def slugify_path_token(raw_token: str) -> str:
        normalized = unicodedata.normalize("NFKD", raw_token)
        ascii_token = normalized.encode("ascii", "ignore").decode("ascii")
        return re.sub(r"[^A-Za-z0-9_./-]+", "_", ascii_token).strip("_")

    def preferred_code_extension(self) -> str:
        counts: dict[str, int] = {}
        for entry in self.inventory.snapshot.files:
            suffix = PurePosixPath(entry.path).suffix.lower()
            if suffix not in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".java", ".rs"}:
                continue
            counts[suffix] = counts.get(suffix, 0) + 1
        if not counts:
            return ".py"
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]

    @staticmethod
    def candidate_tokens(text: str) -> tuple[str, ...]:
        tokens: list[str] = []
        for raw_token in TOKEN_RE.findall(text.lower()):
            cleaned = raw_token.strip("./-")
            if len(cleaned) < 3 or cleaned in PIPELINE_STOPWORDS:
                continue
            tokens.append(cleaned)
            if "/" in cleaned:
                tokens.extend(part for part in cleaned.split("/") if len(part) >= 3)
            if "." in cleaned and "/" not in cleaned:
                tokens.extend(part for part in cleaned.split(".") if len(part) >= 3)
        return tuple(dict.fromkeys(token for token in tokens if token not in PIPELINE_STOPWORDS))


def _inventory_match_score(path: str, keywords: list[str], entry_score: float, token: str) -> float:
    path_lower = path.lower()
    pure = PurePosixPath(path_lower)
    stem = pure.stem
    name = pure.name
    module_name = _module_name_from_path(path_lower)
    if token == name:
        return 10.0 + entry_score
    if token == stem:
        return 8.5 + entry_score
    if module_name and token == module_name:
        return 10.0 + entry_score
    if module_name and module_name.endswith(f".{token}"):
        return 8.0 + entry_score
    if (
        path_lower.endswith(f"/{token}.py")
        or path_lower.endswith(f"/{token}.ts")
        or path_lower.endswith(f"/{token}.js")
    ):
        return 7.5 + entry_score
    if f"/{token}/" in f"/{path_lower}/":
        return 5.0 + entry_score
    if token in keywords and (token in path_lower or token == stem):
        return 4.5 + entry_score
    return 0.0


def _inventory_module_map(inventory: ProjectInventory) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in inventory.snapshot.files:
        module_name = _module_name_from_path(entry.path)
        if module_name:
            mapping[module_name] = entry.path
    return mapping


def _python_imports(content: str) -> tuple[str, ...]:
    imports: list[str] = []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return ()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imports.append(node.module)
    return tuple(dict.fromkeys(imports))


def _test_candidates_for_path(path: str) -> tuple[str, ...]:
    stem = PurePosixPath(path).stem
    parent = PurePosixPath(path).parent.as_posix()
    if parent in {"", "."}:
        return (f"tests/test_{stem}.py", f"tests/{stem}_test.py")
    package_test_dir = parent.replace("\\", "/")
    return (
        f"tests/test_{stem}.py",
        f"tests/{stem}_test.py",
        f"{package_test_dir}/test_{stem}.py",
        f"{package_test_dir}/{stem}_test.py",
    )


def _module_name_from_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    if not normalized.endswith(".py"):
        return ""
    if normalized == "__init__.py":
        return ""
    if normalized.endswith("/__init__.py"):
        normalized = normalized[: -len("/__init__.py")]
    else:
        normalized = normalized[:-3]
    return normalized.replace("/", ".").strip(".")
