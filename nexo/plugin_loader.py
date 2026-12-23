from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from nexo.commands.base import CommandPlugin
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.data_paths import workspace_plugins_dir
from nexo.intent_classifier import PUBLIC_CONTROL_COMMANDS
from nexo.plugin_packages import PluginPackages
from nexo.plugin_schema import PluginManifest
from nexo.tools import LEGACY_TOOL_EQUIVALENTS


@dataclass(frozen=True)
class PluginLoadResult:
    plugins: list[CommandPlugin]
    errors: tuple[str, ...]
    quarantined: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ValidatedPluginSource:
    path: Path
    label: str
    source_text: str
    source_hash: str
    manifest: PluginManifest
    class_names: tuple[str, ...]
    class_name: str | None


class PluginLoader:
    def __init__(
        self,
        workspace_path: Path,
        *,
        explicit_specs: tuple[str, ...] = (),
        load_workspace_plugins: bool = False,
        allowlist: frozenset[str] | None = None,
    ) -> None:
        self.workspace_path = workspace_path
        self.explicit_specs = explicit_specs
        self.load_workspace_plugins = load_workspace_plugins
        # NEXO-AUDIT-022: allowlist opcional por digest sha256 del codigo del plugin.
        # Si esta definida (param o env NEXO_PLUGIN_ALLOWLIST), SOLO se ejecutan plugins
        # cuyo source_hash este listado; cualquier otro queda en cuarentena. Fija que
        # bytes exactos pueden ejecutarse: cualquier drift del archivo cambia el digest y
        # vuelve a requerir aprobacion explicita. Vacia = comportamiento previo (opt-in).
        self._allowlist = allowlist if allowlist is not None else _plugin_allowlist_from_env()
        self._quarantined: set[str] = set()
        self._module_cache: dict[tuple[str, str], ModuleType] = {}

    def load(self) -> PluginLoadResult:
        plugins: list[CommandPlugin] = [BuiltinCommandPlugin()]
        errors: list[str] = []
        seen: set[str] = {_plugin_id(plugins[0])}

        workspace_root = self.workspace_path.resolve()
        plugin_dir = workspace_plugins_dir(workspace_root)
        if self.load_workspace_plugins and plugin_dir.exists() and plugin_dir.is_dir():
            for plugin_file in sorted(plugin_dir.glob("*.py")):
                if plugin_file.name == "__init__.py":
                    continue
                loaded, load_errors = self._load_plugins_from_file(plugin_file, allowed_root=plugin_dir)
                errors.extend(load_errors)
                _append_plugins(plugins, loaded, seen)

        managed = PluginPackages(workspace_root)
        try:
            entries = managed.entries()
        except (OSError, ValueError, TypeError):
            errors.append("No se pudo leer el consentimiento de plugins gestionados")
            entries = {}
        for item_id, entry in entries.items():
            if entry["enabled"]:
                loaded, load_errors = self._load_plugins_from_file(managed.target(item_id), allowed_root=managed.root)
                errors.extend(load_errors)
                _append_plugins(plugins, loaded, seen)

        for spec in self.explicit_specs:
            loaded, load_errors = self._load_plugins_from_spec(spec)
            errors.extend(load_errors)
            _append_plugins(plugins, loaded, seen)

        return PluginLoadResult(plugins=plugins, errors=tuple(errors), quarantined=tuple(sorted(self._quarantined)))

    def _load_plugins_from_spec(self, spec: str) -> tuple[list[CommandPlugin], list[str]]:
        if spec in self._quarantined:
            return [], [f"Plugin en cuarentena omitido: '{spec}'."]
        module_ref, _, class_name = spec.partition(":")
        try:
            plugin_path = self._spec_to_workspace_file(module_ref)
        except Exception as exc:
            self._quarantined.add(spec)
            return [], [f"Plugin en cuarentena '{spec}': no pudo resolverse ({exc})"]
        return self._load_plugins_from_file(
            plugin_path,
            label=spec,
            allowed_root=self.workspace_path,
            class_name=class_name or None,
        )

    def _load_plugins_from_file(
        self,
        path: Path,
        *,
        label: str | None = None,
        allowed_root: Path | None = None,
        class_name: str | None = None,
    ) -> tuple[list[CommandPlugin], list[str]]:
        source_label = label or str(path)
        if source_label in self._quarantined:
            return [], [f"Plugin en cuarentena omitido: '{source_label}'."]
        try:
            source = _read_validated_plugin_source(
                path,
                label=source_label,
                allowed_root=allowed_root or self.workspace_path,
                class_name=class_name,
            )
        except Exception as exc:
            self._quarantined.add(source_label)
            return [], [f"Plugin en cuarentena '{source_label}': no pudo validarse ({exc})"]
        try:
            expected = PluginPackages(self.workspace_path).approved_digest(path)
            if expected is not None and source.source_hash != expected:
                raise ValueError("El codigo del plugin cambio desde el consentimiento")
        except (OSError, ValueError, TypeError):
            self._quarantined.add(source_label)
            return [], ["Plugin gestionado en cuarentena: consentimiento ausente o digest distinto"]
        if self._allowlist and source.source_hash not in self._allowlist:
            # NEXO-AUDIT-022: con allowlist activa, un digest no listado NO se ejecuta.
            self._quarantined.add(source_label)
            return [], [
                f"Plugin en cuarentena '{source_label}': digest sha256 {source.source_hash[:16]} "
                "no esta en la allowlist (NEXO_PLUGIN_ALLOWLIST)."
            ]
        try:
            module = _load_module_from_source(source, cache=self._module_cache, workspace_path=self.workspace_path)
        except Exception as exc:
            self._quarantined.add(source_label)
            return [], [f"Plugin en cuarentena '{source_label}': no pudo cargarse ({exc})"]
        plugins, errors = _instantiate_external_plugins(
            module,
            source_label=source_label,
            class_name=source.class_name,
            validated_manifest=source.manifest,
        )
        if errors and not plugins:
            self._quarantined.add(source_label)
            errors = [f"Plugin en cuarentena '{source_label}': {error}" for error in errors]
        return plugins, errors

    def _spec_to_workspace_file(self, module_ref: str) -> Path:
        raw = module_ref.strip()
        if not raw:
            raise ValueError("spec vacio")
        candidate = Path(raw)
        if raw.endswith(".py") or candidate.suffix == ".py":
            return candidate if candidate.is_absolute() else self.workspace_path / candidate
        if not all(part.isidentifier() for part in raw.split(".")):
            raise ValueError("spec de modulo invalido")
        return self.workspace_path.joinpath(*raw.split(".")).with_suffix(".py")


def _plugin_allowlist_from_env() -> frozenset[str]:
    """Digests sha256 permitidos para ejecutar plugins (NEXO-AUDIT-022).

    Lee ``NEXO_PLUGIN_ALLOWLIST`` (separada por comas o ';'). Acepta entradas
    ``digest`` o ``nombre:digest`` (se toma el ultimo segmento como digest). Vacia
    -> sin allowlist (no se restringe por digest)."""
    raw = os.getenv("NEXO_PLUGIN_ALLOWLIST", "")
    entries = {part.strip().lower() for part in raw.replace(";", ",").split(",") if part.strip()}
    return frozenset(entry.split(":")[-1] for entry in entries)


def _append_plugins(target: list[CommandPlugin], candidates: list[CommandPlugin], seen: set[str]) -> None:
    for plugin in candidates:
        identifier = _plugin_id(plugin)
        if identifier in seen:
            continue
        seen.add(identifier)
        target.append(plugin)


def _plugin_id(plugin: CommandPlugin) -> str:
    return f"{plugin.__class__.__module__}:{plugin.__class__.__name__}"


def _instantiate_external_plugins(
    module: ModuleType,
    *,
    source_label: str,
    class_name: str | None = None,
    validated_manifest: PluginManifest | None = None,
) -> tuple[list[CommandPlugin], list[str]]:
    errors: list[str] = []
    module_manifest = validated_manifest or getattr(module, "MANIFEST", None)

    if class_name:
        candidate = getattr(module, class_name, None)
        if not inspect.isclass(candidate) or not issubclass(candidate, CommandPlugin):
            return [], [f"El plugin '{source_label}' no expone una clase valida '{class_name}'."]
        classes: list[type[object]] = [candidate]
    elif hasattr(module, "PLUGIN_CLASSES"):
        classes = [item for item in module.PLUGIN_CLASSES if inspect.isclass(item)]
    elif hasattr(module, "PLUGIN_CLASS"):
        candidate = module.PLUGIN_CLASS
        classes = [candidate] if inspect.isclass(candidate) else []
    else:
        classes = [
            candidate
            for _, candidate in inspect.getmembers(module, inspect.isclass)
            if candidate.__module__ == module.__name__
            and issubclass(candidate, CommandPlugin)
            and candidate is not CommandPlugin
        ]

    if not classes:
        return [], [f"El plugin '{source_label}' no expone clases CommandPlugin validas."]

    plugins: list[CommandPlugin] = []
    for candidate in sorted(classes, key=lambda item: item.__name__):
        if not issubclass(candidate, CommandPlugin):
            errors.append(
                f"El plugin '{source_label}' contiene '{candidate.__name__}', que no hereda de CommandPlugin."
            )
            continue
        manifest_payload = validated_manifest or getattr(candidate, "MANIFEST", None) or module_manifest
        if manifest_payload is None:
            errors.append(f"Plugin externo omitido: '{source_label}' no define MANIFEST.")
            continue
        try:
            manifest = PluginManifest.from_object(manifest_payload)
        except ValueError as exc:
            errors.append(f"Plugin externo omitido: '{source_label}' tiene MANIFEST invalido: {exc}")
            continue
        collisions = _manifest_command_collisions(manifest)
        if collisions:
            errors.append(
                f"Plugin externo omitido: '{source_label}' declara comando(s) reservados: " + ", ".join(collisions)
            )
            continue
        try:
            plugins.append(candidate())
        except Exception as exc:
            errors.append(f"No pude instanciar el plugin '{candidate.__name__}' desde '{source_label}': {exc}")
    return plugins, errors


def _manifest_command_collisions(manifest: PluginManifest) -> tuple[str, ...]:
    reserved = {command.lower() for command in PUBLIC_CONTROL_COMMANDS}
    reserved.update(command.lower() for command in LEGACY_TOOL_EQUIVALENTS)
    commands = {command.lower() for command in manifest.commands}
    return tuple(sorted(commands & reserved))


def _read_validated_plugin_source(
    path: Path,
    *,
    label: str,
    allowed_root: Path,
    class_name: str | None,
) -> _ValidatedPluginSource:
    resolved = _resolve_plugin_file(path, allowed_root=allowed_root)
    source_text = resolved.read_text(encoding="utf-8")
    source_hash = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    manifest_payload, class_names, manifest_class = _extract_static_manifest(source_text, class_name=class_name)
    manifest = PluginManifest.from_object(manifest_payload)
    collisions = _manifest_command_collisions(manifest)
    if collisions:
        raise ValueError("declara comando(s) reservados: " + ", ".join(collisions))
    effective_class = class_name or manifest.entry_point or manifest_class
    if class_name and manifest.entry_point and manifest.entry_point != class_name:
        raise ValueError("entry_point no coincide con la clase solicitada")
    if effective_class and effective_class not in class_names:
        raise ValueError(f"entry point no encontrado: {effective_class}")
    if not class_names:
        raise ValueError("no declara clases de plugin")
    return _ValidatedPluginSource(
        path=resolved,
        label=label,
        source_text=source_text,
        source_hash=source_hash,
        manifest=manifest,
        class_names=class_names,
        class_name=effective_class,
    )


def _resolve_plugin_file(path: Path, *, allowed_root: Path) -> Path:
    try:
        base = allowed_root.resolve()
        resolved = path.resolve(strict=False)
    except OSError as exc:
        raise ValueError("ruta de plugin invalida") from exc
    if resolved == base or base not in resolved.parents:
        raise ValueError("la ruta del plugin escapa del directorio permitido")
    if resolved.name == "__init__.py":
        raise ValueError("no se cargan paquetes como plugins de workspace")
    if resolved.suffix.lower() != ".py":
        raise ValueError("el plugin debe ser un archivo .py")
    if not resolved.is_file():
        raise FileNotFoundError(f"no existe el plugin: {path}")
    return resolved


def _extract_static_manifest(
    source_text: str,
    *,
    class_name: str | None,
) -> tuple[object, tuple[str, ...], str | None]:
    try:
        tree = ast.parse(source_text)
    except SyntaxError as exc:
        raise ValueError("codigo de plugin no parseable") from exc
    class_names: list[str] = []
    class_manifests: dict[str, object] = {}
    module_manifest: object | None = None
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            class_names.append(node.name)
            for item in node.body:
                assigned = _literal_manifest_assignment(item)
                if assigned is not None:
                    class_manifests[node.name] = assigned
        assigned = _literal_manifest_assignment(node)
        if assigned is not None:
            module_manifest = assigned
    if module_manifest is not None:
        return module_manifest, tuple(class_names), None
    if class_name:
        if class_name in class_manifests:
            return class_manifests[class_name], tuple(class_names), class_name
        raise ValueError("MANIFEST ausente o no literal para la clase solicitada")
    if len(class_manifests) == 1:
        selected_class, payload = next(iter(class_manifests.items()))
        return payload, tuple(class_names), selected_class
    if class_manifests:
        raise ValueError("MANIFEST por clase ambiguo; declara entry_point")
    raise ValueError("no define MANIFEST estatico")


def _literal_manifest_assignment(node: ast.AST) -> object | None:
    value_node: ast.AST | None = None
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == "MANIFEST" for target in node.targets
    ):
        value_node = node.value
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "MANIFEST":
        value_node = node.value
    if value_node is None:
        return None
    try:
        return ast.literal_eval(value_node)
    except (ValueError, SyntaxError) as exc:
        raise ValueError("MANIFEST debe ser un literal seguro") from exc


def _load_module_from_source(
    source: _ValidatedPluginSource,
    *,
    cache: dict[tuple[str, str], ModuleType],
    workspace_path: Path,
) -> ModuleType:
    cache_key = (str(source.path), source.source_hash)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    module_name = f"_chatbot_plugin_{source.path.stem}_{source.source_hash[:16]}"
    spec = importlib.util.spec_from_loader(module_name, loader=None, origin=str(source.path))
    module = ModuleType(module_name)
    module.__file__ = str(source.path)
    module.__package__ = ""
    module.__spec__ = spec
    previous = sys.modules.get(module_name)
    sys.modules[module_name] = module
    try:
        code = compile(source.source_text, str(source.path), "exec")
        with _workspace_on_sys_path(workspace_path):
            exec(code, module.__dict__)
    except Exception:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        raise
    cache[cache_key] = module
    return module


@contextmanager
def _workspace_on_sys_path(workspace_path: Path):
    raw_path = str(workspace_path.resolve())
    if raw_path in sys.path:
        yield
        return
    sys.path.insert(0, raw_path)
    try:
        yield
    finally:
        try:
            sys.path.remove(raw_path)
        except ValueError:
            pass
