from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nexo.skills.manifest import SkillManifest


@dataclass(frozen=True)
class SkillRecord:
    manifest: SkillManifest
    root: Path
    source: str
    digest_sha256: str
    instructions_text: str
    status: str = "available"
    reason: str = ""

    def to_dict(self, *, workspace: Path | None = None) -> dict[str, Any]:
        path = str(self.root)
        if workspace is not None:
            try:
                path = self.root.relative_to(workspace).as_posix()
            except ValueError:
                pass
        return {
            **self.manifest.to_dict(),
            "source": self.source,
            "path": path,
            "digest_sha256": self.digest_sha256,
            "status": self.status,
            "reason": self.reason,
            "instructions_loaded": bool(self.instructions_text),
        }


@dataclass(frozen=True)
class SkillLoadResult:
    records: tuple[SkillRecord, ...] = ()
    errors: tuple[str, ...] = ()


# A12 (informe #25): igual que extras, el digest de arbol v1 no enmarcaba el
# contenido y admitia arboles ambiguos (contenido de un archivo absorbiendo la
# cabecera forjada del siguiente). v2 etiqueta esquema y prefija tamanos.
_SKILL_TREE_DIGEST_SCHEME_V2 = b"nexo-skill-tree-digest-v2\x00"


def _digest_tree(root: Path) -> str:
    digest = hashlib.sha256()
    digest.update(_SKILL_TREE_DIGEST_SCHEME_V2)
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _read_skill(root: Path, *, source: str) -> SkillRecord:
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("falta manifest.json")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest = SkillManifest.from_object(payload)
    instructions_path = root / manifest.instructions
    if not instructions_path.is_file():
        raise ValueError(f"falta el archivo de instrucciones: {manifest.instructions}")
    instructions = instructions_path.read_text(encoding="utf-8")
    for resource in manifest.resources:
        if not (root / resource).is_file():
            raise ValueError(f"falta el recurso declarado: {resource}")
    return SkillRecord(
        manifest=manifest,
        root=root,
        source=source,
        digest_sha256=_digest_tree(root),
        instructions_text=instructions,
    )


def _skill_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if path.is_dir() and not path.name.startswith("."))


def discover_skills(workspace_path: Path, *, include_builtins: bool = True) -> SkillLoadResult:
    workspace = Path(workspace_path).resolve()
    roots: list[tuple[Path, str]] = []
    if include_builtins:
        roots.append((Path(__file__).with_name("builtin"), "builtin"))
    roots.append((workspace / "skills", "workspace"))
    records: list[SkillRecord] = []
    errors: list[str] = []
    seen: set[str] = set()
    for root, source in roots:
        for skill_dir in _skill_dirs(root):
            try:
                record = _read_skill(skill_dir, source=source)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                errors.append(f"Skill {source} en cuarentena '{skill_dir.name}': {exc}")
                continue
            if not record.manifest.compatible():
                record = replace(
                    record,
                    status="incompatible",
                    reason="Skill incompatible con la plataforma o arquitectura actual",
                )
            if record.manifest.skill_id in seen:
                errors.append(f"Skill duplicada omitida: {record.manifest.skill_id}")
                continue
            seen.add(record.manifest.skill_id)
            records.append(record)
    return SkillLoadResult(records=tuple(records), errors=tuple(errors))


def load_skill(workspace_path: Path, skill_id: str) -> SkillRecord:
    result = discover_skills(workspace_path)
    for record in result.records:
        if record.manifest.skill_id == skill_id:
            return record
    raise KeyError(f"Skill no disponible: {skill_id}")
