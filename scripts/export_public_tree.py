#!/usr/bin/env python3
"""Exporta el arbol publico de Nexo segun ``release/public-manifest.txt``.

Este repo es el privado (historial completo). El repo publico (open core) se
genera copiando solo los archivos de las secciones exportables del manifiesto
y nace con historial nuevo.

Uso:
    python scripts/export_public_tree.py --check
    python scripts/export_public_tree.py --scan-personal-paths
    python scripts/export_public_tree.py --out DIR [--ref REF] [--allow-personal-paths]

--check
    Cada archivo trackeado por git debe pertenecer a exactamente una seccion
    del manifiesto del arbol de trabajo. Lista los archivos sin clasificar o
    clasificados dos veces.
--scan-personal-paths
    Busca rutas personales de las maquinas de desarrollo en los archivos del
    arbol de trabajo que pueden acabar en el repo publico y las lista.
--out DIR
    Exporta los archivos publicos del commit REF (por defecto HEAD) a DIR, que
    debe estar vacio y fuera del repo. Archivos, contenido y manifiesto salen
    de ese commit (blobs con finales de linea canonicos), no del arbol de
    trabajo, para que el export sea reproducible; --manifest fuerza otro
    manifiesto. Antes valida la clasificacion y busca rutas personales: si hay
    coincidencias no escribe nada, salvo con --allow-personal-paths (quedan
    listadas como advertencia).

Codigos de salida: 0 = OK, 1 = hallazgos, 2 = error de uso o de entorno.
Solo usa la biblioteca estandar: tambien tiene que funcionar en el repo publico.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path("release") / "public-manifest.txt"

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

EXPORTED_SECTIONS = ("product", "dev-tooling")
PRIVATE_SECTIONS = ("private", "agent-tooling")
KNOWN_SECTIONS = EXPORTED_SECTIONS + PRIVATE_SECTIONS

# Rutas de usuario de las maquinas de desarrollo que no deben llegar al repo
# publico. Los separadores aceptan "/" o "\" repetidos (rutas escapadas en
# codigo o JSON) y la busqueda ignora mayusculas. Las etiquetas y expresiones
# estan escritas para que este archivo no coincida consigo mismo.
PERSONAL_PATH_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("ruta de usuario Estudiante-10", re.compile(rb"C:[\\/]+Users[\\/]+Estudiante-10", re.IGNORECASE)),
    ("carpeta New project en F:", re.compile(rb"F:[\\/]+New(?: |%20)project", re.IGNORECASE)),
    ("ruta de usuario Carlos", re.compile(rb"C:[\\/]+Users[\\/]+Carlos", re.IGNORECASE)),
)
# Una sola pasada por archivo: un grupo por patron, en el mismo orden.
_PERSONAL_PATH_SCANNER = re.compile(
    b"|".join(b"(" + regex.pattern + b")" for _, regex in PERSONAL_PATH_PATTERNS),
    re.IGNORECASE,
)

_EXECUTABLE_MODE = "100755"
_REGULAR_MODES = {"100644", _EXECUTABLE_MODE}


class ManifestError(ValueError):
    """El manifiesto no se puede leer o tiene una regla invalida."""


class GitError(RuntimeError):
    """Un comando git fallo o devolvio una salida inesperada."""


class ExportError(RuntimeError):
    """La exportacion no se puede hacer (directorio, commit o arbol invalidos)."""

    def __init__(self, message: str, *, exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Manifiesto
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    pattern: str
    line: int
    regex: re.Pattern[str]
    negated: bool = False

    def matches(self, path: str) -> bool:
        return self.regex.fullmatch(path) is not None

    def render(self) -> str:
        return f"!{self.pattern}" if self.negated else self.pattern


@dataclass
class Section:
    name: str
    line: int
    includes: list[Rule] = field(default_factory=list)
    excludes: list[Rule] = field(default_factory=list)

    @property
    def exported(self) -> bool:
        return self.name in EXPORTED_SECTIONS

    def matches(self, path: str) -> bool:
        if not any(rule.matches(path) for rule in self.includes):
            return False
        return not any(rule.matches(path) for rule in self.excludes)


@dataclass(frozen=True)
class Manifest:
    sections: tuple[Section, ...]

    def sections_for(self, path: str) -> tuple[str, ...]:
        return tuple(section.name for section in self.sections if section.matches(path))

    def is_exported(self, path: str) -> bool:
        names = self.sections_for(path)
        return len(names) == 1 and names[0] in EXPORTED_SECTIONS

    def is_private(self, path: str) -> bool:
        """True si alguna seccion no exportable reclama el archivo."""
        return any(name in PRIVATE_SECTIONS for name in self.sections_for(path))

    def is_private_only(self, path: str) -> bool:
        """True si el archivo tiene una clasificacion privada inequivoca."""
        names = self.sections_for(path)
        return len(names) == 1 and names[0] in PRIVATE_SECTIONS


def compile_glob(pattern: str, *, line: int = 0) -> re.Pattern[str]:
    """Traduce un glob anclado a la raiz a una expresion para ``fullmatch``."""
    where = f"linea {line}: " if line else ""
    if not pattern:
        raise ManifestError(f"{where}patron vacio")
    if "\\" in pattern:
        raise ManifestError(f"{where}usa '/' como separador: {pattern!r}")
    if pattern.startswith("/"):
        raise ManifestError(f"{where}los patrones ya estan anclados a la raiz; quita la '/' inicial: {pattern!r}")
    if pattern.endswith("/"):
        raise ManifestError(f"{where}para un directorio usa '{pattern}**': {pattern!r}")
    segments = pattern.split("/")
    parts: list[str] = []
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            parts.append(".*" if last else "(?:[^/]+/)*")
            continue
        if not segment:
            raise ManifestError(f"{where}segmento vacio ('//'): {pattern!r}")
        if "**" in segment:
            raise ManifestError(f"{where}'**' debe ocupar un segmento completo: {pattern!r}")
        regex = "".join("[^/]*" if char == "*" else "[^/]" if char == "?" else re.escape(char) for char in segment)
        parts.append(regex if last else f"{regex}/")
    return re.compile("".join(parts))


def parse_manifest(text: str) -> Manifest:
    sections: list[Section] = []
    current: Section | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if name not in KNOWN_SECTIONS:
                raise ManifestError(
                    f"linea {number}: seccion desconocida {name!r}; validas: {', '.join(KNOWN_SECTIONS)}"
                )
            if any(section.name == name for section in sections):
                raise ManifestError(f"linea {number}: seccion repetida {name!r}")
            current = Section(name=name, line=number)
            sections.append(current)
            continue
        if current is None:
            raise ManifestError(f"linea {number}: regla fuera de una seccion: {line!r}")
        negated = line.startswith("!")
        pattern = line[1:].strip() if negated else line
        rule = Rule(pattern=pattern, line=number, regex=compile_glob(pattern, line=number), negated=negated)
        (current.excludes if negated else current.includes).append(rule)
    if not sections:
        raise ManifestError("el manifiesto no declara ninguna seccion")
    return Manifest(sections=tuple(sections))


def load_manifest(path: Path) -> Manifest:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"no se pudo leer el manifiesto {path}: {exc}") from exc
    return parse_manifest(text)


# ---------------------------------------------------------------------------
# Clasificacion
# ---------------------------------------------------------------------------


@dataclass
class Classification:
    by_section: dict[str, list[str]]
    unclassified: list[str]
    ambiguous: dict[str, tuple[str, ...]]
    unused_rules: list[tuple[str, Rule]]

    @property
    def ok(self) -> bool:
        return not self.unclassified and not self.ambiguous

    def exported(self) -> list[str]:
        return sorted(path for name in EXPORTED_SECTIONS for path in self.by_section.get(name, ()))

    def total(self) -> int:
        return sum(len(paths) for paths in self.by_section.values()) + len(self.unclassified) + len(self.ambiguous)


def classify(paths: Iterable[str], manifest: Manifest) -> Classification:
    by_section: dict[str, list[str]] = {section.name: [] for section in manifest.sections}
    unclassified: list[str] = []
    ambiguous: dict[str, tuple[str, ...]] = {}
    used: set[tuple[str, int]] = set()
    for path in sorted(set(paths)):
        names: list[str] = []
        for section in manifest.sections:
            included = [rule for rule in section.includes if rule.matches(path)]
            if not included:
                continue
            used.update((section.name, rule.line) for rule in included)
            excluded = [rule for rule in section.excludes if rule.matches(path)]
            if excluded:
                used.update((section.name, rule.line) for rule in excluded)
                continue
            names.append(section.name)
        if not names:
            unclassified.append(path)
        elif len(names) > 1:
            ambiguous[path] = tuple(names)
        else:
            by_section[names[0]].append(path)
    unused = [
        (section.name, rule)
        for section in manifest.sections
        for rule in (*section.includes, *section.excludes)
        if (section.name, rule.line) not in used
    ]
    return Classification(by_section=by_section, unclassified=unclassified, ambiguous=ambiguous, unused_rules=unused)


# ---------------------------------------------------------------------------
# Rutas personales
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class PersonalPathHit:
    path: str
    line: int
    label: str


def scan_personal_paths(items: Iterable[tuple[str, bytes]]) -> list[PersonalPathHit]:
    hits: list[PersonalPathHit] = []
    for path, data in items:
        for match in _PERSONAL_PATH_SCANNER.finditer(data):
            label = PERSONAL_PATH_PATTERNS[(match.lastindex or 1) - 1][0]
            line = data.count(b"\n", 0, match.start()) + 1
            hits.append(PersonalPathHit(path=path, line=line, label=label))
    return sorted(hits)


def format_hits(hits: Sequence[PersonalPathHit], *, lines_per_file: int = 5) -> list[str]:
    by_file: dict[str, list[PersonalPathHit]] = {}
    for hit in hits:
        by_file.setdefault(hit.path, []).append(hit)
    rendered: list[str] = []
    for path, file_hits in by_file.items():
        shown = ", ".join(str(hit.line) for hit in file_hits[:lines_per_file])
        extra = f" (+{len(file_hits) - lines_per_file} mas)" if len(file_hits) > lines_per_file else ""
        labels = ", ".join(sorted({hit.label for hit in file_hits}))
        rendered.append(f"  {path}: lineas {shown}{extra} [{labels}]")
    return rendered


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} fallo: {detail}")
    return completed.stdout


def is_git_checkout(root: Path) -> bool:
    """True si ``root`` es la raiz de un checkout git (no un subdirectorio)."""
    if shutil.which("git") is None:
        return False
    try:
        top = _git(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    except GitError:
        return False
    return bool(top) and Path(top).resolve() == root.resolve()


def tracked_files(root: Path) -> list[str]:
    raw = _git(root, "ls-files", "-z")
    return sorted(item for item in raw.decode("utf-8").split("\0") if item)


@dataclass(frozen=True)
class TreeEntry:
    path: str
    mode: str
    object_id: str


def resolve_commit(root: Path, ref: str) -> str:
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode("ascii").strip()
    except GitError as exc:
        raise ExportError(f"referencia invalida: {ref!r}") from exc


def manifest_at(root: Path, ref: str) -> Manifest | None:
    """Manifiesto tal como esta en el commit ``ref``; None si ese commit no lo tiene."""
    commit = resolve_commit(root, ref)
    try:
        raw = _git(root, "cat-file", "blob", f"{commit}:{DEFAULT_MANIFEST.as_posix()}")
    except GitError:
        return None
    return parse_manifest(raw.decode("utf-8"))


def tree_entries(root: Path, commit: str) -> list[TreeEntry]:
    raw = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit)
    entries: list[TreeEntry] = []
    for record in raw.decode("utf-8").split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) != 3 or not path:
            raise GitError(f"salida inesperada de git ls-tree: {record!r}")
        entries.append(TreeEntry(path=path, mode=fields[0], object_id=fields[2]))
    return entries


def read_blobs(root: Path, object_ids: Sequence[str]) -> dict[str, bytes]:
    unique = list(dict.fromkeys(object_ids))
    if not unique:
        return {}
    raw = _git(root, "cat-file", "--batch", input_bytes=("\n".join(unique) + "\n").encode("ascii"))
    blobs: dict[str, bytes] = {}
    offset = 0
    for _ in unique:
        header_end = raw.index(b"\n", offset)
        header = raw[offset:header_end].decode("ascii", "replace").split()
        if len(header) != 3 or header[1] != "blob":
            raise GitError(f"objeto inesperado en git cat-file: {' '.join(header)!r}")
        size = int(header[2])
        start = header_end + 1
        blobs[header[0]] = raw[start : start + size]
        offset = start + size + 1
    return blobs


def dirty_paths(root: Path) -> list[str]:
    """Archivos trackeados con cambios sin commit (indice o arbol de trabajo)."""
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no")
    records = raw.decode("utf-8").split("\0")
    paths: list[str] = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if len(record) < 4:
            continue
        paths.append(record[3:])
        if "R" in record[:2] or "C" in record[:2]:
            # Con -z, un rename/copia trae despues la ruta de origen como registro aparte.
            if index < len(records) and records[index]:
                paths.append(records[index])
            index += 1
    return sorted(set(paths))


# ---------------------------------------------------------------------------
# Exportacion
# ---------------------------------------------------------------------------


@dataclass
class ExportResult:
    commit: str
    exported: list[str]
    excluded: int
    hits: list[PersonalPathHit]
    written: bool


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _validate_out_dir(root: Path, out_dir: Path) -> Path:
    target = out_dir.resolve()
    if _is_within(target, root.resolve()):
        raise ExportError(f"el destino debe estar fuera del repo: {target}")
    if target.exists():
        if not target.is_dir():
            raise ExportError(f"el destino existe y no es un directorio: {target}")
        if any(target.iterdir()):
            raise ExportError(f"el destino no esta vacio: {target}")
    return target


def _classification_failure(classification: Classification) -> str:
    lines = ["la clasificacion del commit no es valida:"]
    lines.extend(f"  sin clasificar: {path}" for path in classification.unclassified)
    lines.extend(
        f"  en varias secciones: {path} ({', '.join(names)})" for path, names in classification.ambiguous.items()
    )
    return "\n".join(lines)


def export_tree(
    root: Path,
    out_dir: Path,
    manifest: Manifest,
    *,
    ref: str = "HEAD",
    allow_personal_paths: bool = False,
) -> ExportResult:
    """Escribe en ``out_dir`` los archivos publicos del commit ``ref``.

    No escribe nada si la clasificacion falla, si el arbol tiene enlaces o
    submodulos publicos, o si hay rutas personales y ``allow_personal_paths``
    es False (en ese caso ``ExportResult.written`` es False).
    """
    target = _validate_out_dir(root, out_dir)
    commit = resolve_commit(root, ref)
    entries = tree_entries(root, commit)
    classification = classify((entry.path for entry in entries), manifest)
    if not classification.ok:
        raise ExportError(_classification_failure(classification), exit_code=EXIT_FINDINGS)
    exported_paths = set(classification.exported())
    exported = [entry for entry in entries if entry.path in exported_paths]
    if not exported:
        raise ExportError("el manifiesto no exporta ningun archivo de ese commit", exit_code=EXIT_FINDINGS)
    unsupported = [entry for entry in exported if entry.mode not in _REGULAR_MODES]
    if unsupported:
        listed = ", ".join(f"{entry.path} (modo {entry.mode})" for entry in unsupported)
        raise ExportError(f"enlaces simbolicos o submodulos en archivos publicos: {listed}", exit_code=EXIT_FINDINGS)
    unsafe = [entry.path for entry in exported if any(part in ("", ".", "..") for part in entry.path.split("/"))]
    if unsafe:
        raise ExportError(f"rutas no seguras en el arbol: {', '.join(unsafe)}", exit_code=EXIT_FINDINGS)

    blobs = read_blobs(root, [entry.object_id for entry in exported])
    hits = scan_personal_paths((entry.path, blobs[entry.object_id]) for entry in exported)
    result = ExportResult(
        commit=commit,
        exported=sorted(entry.path for entry in exported),
        excluded=len(entries) - len(exported),
        hits=hits,
        written=False,
    )
    if hits and not allow_personal_paths:
        return result

    target.mkdir(parents=True, exist_ok=True)
    for entry in exported:
        destination = target.joinpath(*entry.path.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(blobs[entry.object_id])
        if entry.mode == _EXECUTABLE_MODE and os.name == "posix":
            destination.chmod(destination.stat().st_mode | 0o111)
    result.written = True
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_summary(classification: Classification) -> None:
    print(f"Archivos trackeados: {classification.total()}")
    for name, paths in classification.by_section.items():
        flag = "exporta" if name in EXPORTED_SECTIONS else "no exporta"
        print(f"  {name:<14} {len(paths):>5}  ({flag})")


def _run_check(root: Path, manifest: Manifest) -> int:
    classification = classify(tracked_files(root), manifest)
    _print_summary(classification)
    if classification.unused_rules:
        print("Reglas sin coincidencias (informativo):")
        for name, rule in classification.unused_rules:
            print(f"  [{name}] linea {rule.line}: {rule.render()}")
    if classification.ok:
        print("OK: cada archivo trackeado pertenece a exactamente una seccion.")
        return EXIT_OK
    if classification.unclassified:
        print(f"FALLO: {len(classification.unclassified)} archivos sin clasificar:")
        for path in classification.unclassified:
            print(f"  {path}")
    if classification.ambiguous:
        print(f"FALLO: {len(classification.ambiguous)} archivos en varias secciones:")
        for path, names in classification.ambiguous.items():
            print(f"  {path} ({', '.join(names)})")
    print("Ajusta release/public-manifest.txt para que cada archivo caiga en una sola seccion.")
    return EXIT_FINDINGS


def _run_scan(root: Path, manifest: Manifest) -> int:
    # Se revisa todo lo que podria publicarse: lo exportable y lo que aun no
    # tiene una clasificacion privada inequivoca.
    candidates = [path for path in tracked_files(root) if not manifest.is_private_only(path)]
    items: list[tuple[str, bytes]] = []
    missing: list[str] = []
    for rel in candidates:
        try:
            items.append((rel, root.joinpath(*rel.split("/")).read_bytes()))
        except OSError:
            missing.append(rel)
    hits = scan_personal_paths(items)
    print(f"Archivos publicos revisados: {len(items)}")
    if missing:
        print(f"AVISO: {len(missing)} archivos trackeados no existen en el arbol de trabajo (no revisados).")
    if not hits:
        print("OK: sin rutas personales en archivos publicos.")
        return EXIT_OK
    files = sorted({hit.path for hit in hits})
    print(f"FALLO: rutas personales en {len(files)} archivos publicos ({len(hits)} coincidencias):")
    for line in format_hits(hits):
        print(line)
    return EXIT_FINDINGS


def _run_export(root: Path, manifest: Manifest, out_dir: Path, ref: str, allow_personal_paths: bool) -> int:
    try:
        result = export_tree(root, out_dir, manifest, ref=ref, allow_personal_paths=allow_personal_paths)
    except ExportError as exc:
        print(f"FALLO: {exc}")
        return exc.exit_code
    print(f"Commit exportado: {result.commit} ({ref})")
    print(f"Archivos publicos: {len(result.exported)}; excluidos: {result.excluded}")
    if result.hits:
        files = sorted({hit.path for hit in result.hits})
        verdict = "ADVERTENCIA" if result.written else "FALLO"
        print(f"{verdict}: rutas personales en {len(files)} archivos publicos ({len(result.hits)} coincidencias):")
        for line in format_hits(result.hits):
            print(line)
        if not result.written:
            print("No se escribio nada. Corrige esos archivos o repite con --allow-personal-paths.")
            return EXIT_FINDINGS
        print("Exportado con rutas personales por --allow-personal-paths: NO publicar este arbol asi.")
    if ref == "HEAD":
        watched = {*result.exported, DEFAULT_MANIFEST.as_posix()}
        pending = [path for path in dirty_paths(root) if path in watched]
        if pending:
            print(f"AVISO: {len(pending)} archivos publicos tienen cambios sin commit que no se exportaron:")
            for path in pending:
                print(f"  {path}")
    print(f"Destino: {out_dir.resolve()}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Clasifica y exporta el arbol publico de Nexo segun release/public-manifest.txt.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exige que cada archivo trackeado caiga en una sola seccion")
    mode.add_argument(
        "--scan-personal-paths",
        action="store_true",
        help="busca rutas personales en los archivos publicos del arbol de trabajo",
    )
    mode.add_argument(
        "--out", type=Path, metavar="DIR", help="exporta los archivos publicos a DIR (vacio, fuera del repo)"
    )
    parser.add_argument("--ref", default=None, help="con --out: commit a exportar (por defecto HEAD)")
    parser.add_argument(
        "--allow-personal-paths",
        action="store_true",
        help="con --out: exporta aunque haya rutas personales y las lista como advertencia",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="manifiesto alternativo (por defecto: el del arbol de trabajo; con --out, el del commit exportado)",
    )
    return parser


def _resolve_manifest(root: Path, args: argparse.Namespace, ref: str) -> Manifest:
    if args.manifest is not None:
        return load_manifest(args.manifest)
    if args.out is None:
        return load_manifest(root / DEFAULT_MANIFEST)
    manifest = manifest_at(root, ref)
    if manifest is None:
        raise ManifestError(f"el commit {ref} no contiene {DEFAULT_MANIFEST.as_posix()}; pasa --manifest")
    return manifest


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.out is None and (args.ref is not None or args.allow_personal_paths):
        parser.error("--ref y --allow-personal-paths solo valen con --out")
    if not is_git_checkout(root):
        print(f"ERROR: {root} no es la raiz de un checkout git; este comando necesita git.")
        return EXIT_ERROR
    ref = args.ref or "HEAD"
    try:
        manifest = _resolve_manifest(root, args, ref)
        if args.check:
            return _run_check(root, manifest)
        if args.scan_personal_paths:
            return _run_scan(root, manifest)
        return _run_export(root, manifest, args.out, ref, args.allow_personal_paths)
    except ManifestError as exc:
        print(f"ERROR: manifiesto invalido: {exc}")
        return EXIT_ERROR
    except ExportError as exc:
        print(f"ERROR: {exc}")
        return exc.exit_code
    except GitError as exc:
        print(f"ERROR: {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
