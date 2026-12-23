from __future__ import annotations

import ast
import logging
import re
from dataclasses import dataclass

from nexo.inventory import ProjectInventory
from nexo.patcher import (
    PatchOperation,
    PendingPatch,
    ProposedFileChange,
    RepoPatcher,
    normalize_patch_operation,
    patch_extraction_errors,
)
from nexo.project_context import ProjectContextManager
from nexo.structured_outputs import StructuredOutputParser
from nexo.validation_profiles import ValidationProfile, extract_evidence_paths

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ValidationResult:
    status: str
    issues: tuple[str, ...] = ()
    guidance: tuple[str, ...] = ()
    classification: str = ""

    @property
    def requires_revision(self) -> bool:
        return self.status in {"REVISE", "FAIL"}


def parse_validation_report(raw_report: str) -> ValidationResult:
    status = "PASS"
    issues: list[str] = []
    guidance: list[str] = []
    section = ""
    for raw_line in raw_report.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("STATUS:"):
            value = line.split(":", 1)[1].strip().upper()
            if value in {"PASS", "REVISE", "FAIL"}:
                status = value
            else:
                status = "REVISE"
                issues.append(f"STATUS desconocido en reporte de validacion: {value or '<vacio>'}.")
            continue
        if upper.startswith("ISSUES:"):
            section = "issues"
            continue
        if upper.startswith("GUIDANCE:"):
            section = "guidance"
            continue
        if not line.startswith("- "):
            continue
        item = line[2:].strip()
        if not item:
            continue
        if section == "issues":
            issues.append(item)
        elif section == "guidance":
            guidance.append(item)
    return ValidationResult(status=status, issues=tuple(issues), guidance=tuple(guidance))


class ResponseValidator:
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory,
        patcher: RepoPatcher,
        safety_monitor=None,
    ) -> None:
        self.project_context = project_context
        self.inventory = inventory
        self.patcher = patcher
        self.safety_monitor = safety_monitor
        self.structured_parser = StructuredOutputParser()

    def validate(
        self,
        *,
        user_input: str,
        response: str,
        effective_mode: str,
        route_reason: str,
        retrieval_paths: tuple[str, ...],
        evidence_paths: tuple[str, ...] = (),
        validation_profile: ValidationProfile | None = None,
        profile_advisory: bool = False,
    ) -> ValidationResult:
        issues: list[str] = []
        guidance: list[str] = []
        allowed_paths = evidence_paths or retrieval_paths
        profile_issues = validation_profile.coverage_issues(response) if validation_profile is not None else ()
        if profile_advisory:
            # Perfil derivado implicitamente del turno: su cobertura solo informa (log) y
            # no fuerza revision ni cambia el resultado del turno respecto al validador base.
            if profile_issues:
                LOGGER.info("validation_profile_advisory: %s", "; ".join(profile_issues))
            profile_issues = ()
        issues.extend(profile_issues)
        if validation_profile is not None:
            allowed_paths = validation_profile.artifact_paths or allowed_paths

        issues.extend(self._unverified_action_claims(response))
        issues.extend(self._instruction_coverage_issues(user_input, response))

        structured_patch = self.structured_parser.parse_patch_output(response)
        structured_review = (
            self.structured_parser.parse_review_output(response)
            if effective_mode == "revision" or (validation_profile and validation_profile.requires_review_structure)
            else None
        )
        pending_patch = self.patcher.extract(response)
        extraction_errors = () if pending_patch is not None else patch_extraction_errors(self.patcher, response)
        if extraction_errors:
            # El modelo intento un patch (SEARCH/REPLACE o `edits`) que no se pudo aplicar: el
            # error rico (lineas reales cercanas) vuelve al modelo para que se autocorrija.
            issues.extend(f"Patch no aplicable: {error}" for error in extraction_errors)
            guidance.append(
                "Corrige los bloques SEARCH/REPLACE copiando el SEARCH literal desde las lineas reales indicadas, "
                "o entrega el archivo completo marcado con `path=<ruta>`."
            )
        if pending_patch:
            issues.extend(self._patch_target_issues(pending_patch, route_reason))
            issues.extend(self._local_import_issues(pending_patch))
            if structured_patch:
                issues.extend(self._structured_patch_issues(structured_patch))
            if not guidance:
                guidance.append(
                    "Asegura rutas validas dentro del proyecto y usa bloques SEARCH/REPLACE para editar archivos "
                    "existentes (archivo completo solo si es nuevo o el cambio es masivo)."
                )

        needs_patch = (
            validation_profile.requires_patch
            if validation_profile
            else route_reason in {"stack_trace_o_error", "fix_request"}
        )
        if needs_patch and pending_patch is None and not extraction_errors:
            issues.append(
                "En modo debug/fix faltó un patch aplicable (bloques SEARCH/REPLACE, JSON estructurado o `path=`)."
            )
            guidance.append(
                "Incluye bloques `path=<ruta>` + SEARCH/REPLACE, JSON fenced con `changes`, "
                "o un bloque de codigo completo con `path=<ruta>`."
            )

        needs_review = (
            validation_profile.requires_review_structure
            if validation_profile
            else effective_mode == "revision" or route_reason == "revision_tecnica"
        )
        if needs_review:
            revision_issues = self._validate_review_structure(response, structured_review, profile=validation_profile)
            if revision_issues:
                issues.extend(revision_issues)
                guidance.append(
                    "En modo revision incluye riesgos o problemas, validacion/tests y evidencia concreta de archivo o linea."
                )
            if allowed_paths:
                grounding_issues = self._grounding_issues(response, allowed_paths)
                if grounding_issues:
                    issues.extend(grounding_issues)
                    guidance.append(
                        "Cita solo rutas recuperadas de la evidencia local (ruta[:linea]). "
                        "No incluyas hallazgos sobre archivos que no están en el contexto recuperado."
                    )
            requests_generation = (
                validation_profile.intent.requests_generation
                if validation_profile
                else self._looks_like_generation_request(user_input)
            )
            if requests_generation:
                gen_issues = self._free_code_generation_issues(response)
                if gen_issues:
                    issues.extend(gen_issues)
                    guidance.append(
                        "En revision no generes bloques de codigo completos sin anclarlos a un archivo especifico del repo."
                    )

        if retrieval_paths and "archivo" not in response.lower() and "ruta" not in response.lower():
            guidance.append("Cita archivos o rutas concretas para anclar mejor la respuesta en evidencia del repo.")

        issues = list(dict.fromkeys(issue for issue in issues if issue))
        guidance = list(dict.fromkeys(item for item in guidance if item))
        status = "REVISE" if issues else "PASS"
        return ValidationResult(
            status=status,
            issues=tuple(issues),
            guidance=tuple(guidance),
            classification="profile_missing" if profile_issues else "",
        )

    def validate_written_files(
        self,
        paths: tuple[str, ...],
        *,
        allow_missing_paths: tuple[str, ...] = (),
    ) -> ValidationResult:
        changes: list[ProposedFileChange] = []
        issues: list[str] = []
        allowed_missing = set(allow_missing_paths)
        for path in paths:
            try:
                target = self.project_context.resolve_path(path)
            except ValueError:
                issues.append(f"La ruta verificada sale del proyecto activo: {path}.")
                continue
            if not target.exists() or not target.is_file():
                if path not in allowed_missing:
                    issues.append(f"El archivo verificado no existe: {path}.")
                continue
            content = target.read_text(encoding="utf-8", errors="replace")
            changes.append(
                ProposedFileChange(
                    path=path,
                    content=content,
                    language=target.suffix.lower().lstrip(".") or "text",
                )
            )

        if changes:
            pending_patch = PendingPatch(changes=tuple(changes))
            issues.extend(self._local_import_issues(pending_patch))

        issues = list(dict.fromkeys(issue for issue in issues if issue))
        guidance: list[str] = []
        if issues:
            guidance.append("Corrige errores estructurales antes de confirmar el cambio final.")
        return ValidationResult(
            status="REVISE" if issues else "PASS",
            issues=tuple(issues),
            guidance=tuple(guidance),
        )

    def _structured_patch_issues(self, structured_patch) -> list[str]:
        issues: list[str] = []
        if not structured_patch.evidence:
            issues.append("El patch estructurado no incluye evidencia del repo.")
        if not structured_patch.verification_steps:
            issues.append("El patch estructurado no incluye pasos de verificacion.")
        for change in structured_patch.changes:
            try:
                operation = normalize_patch_operation(change.operation)
            except ValueError:
                issues.append(f"Operacion estructurada no permitida: {change.operation}.")
                continue
            if not change.path.strip():
                issues.append("Hay un cambio estructurado sin `path`.")
                continue
            try:
                self.project_context.resolve_path(change.path)
            except ValueError:
                issues.append(f"La ruta propuesta sale del proyecto activo: {change.path}.")
            if operation in {PatchOperation.CREATE, PatchOperation.REPLACE} and not change.content.strip():
                issues.append(f"El cambio `{operation.value}` en {change.path} requiere `content` no vacio.")
            if operation == PatchOperation.DELETE and change.content.strip():
                issues.append(f"El cambio `delete` en {change.path} no debe incluir `content`.")
            if operation == PatchOperation.RENAME:
                if not change.new_path.strip():
                    issues.append(f"El cambio `rename` en {change.path} requiere `new_path`.")
                elif change.new_path.strip() == change.path.strip():
                    issues.append(f"El cambio `rename` en {change.path} no puede apuntar al mismo path.")
                else:
                    try:
                        self.project_context.resolve_path(change.new_path)
                    except ValueError:
                        issues.append(f"La ruta destino sale del proyecto activo: {change.new_path}.")
        return issues

    def _patch_target_issues(self, pending_patch: PendingPatch, route_reason: str) -> list[str]:
        issues: list[str] = []
        known_paths = set(self.inventory.snapshot.by_path())
        for change in pending_patch.changes:
            try:
                target = self.project_context.resolve_path(change.path)
            except ValueError:
                issues.append(f"La ruta propuesta sale del proyecto activo: {change.path}.")
                continue
            if not target.parent.exists():
                issues.append(f"La carpeta destino no existe para {change.path}.")
            if (
                route_reason in {"stack_trace_o_error", "fix_request", "code_edit"}
                and change.path not in known_paths
                and target.exists() is False
            ):
                issues.append(f"El fix propone escribir {change.path}, pero ese archivo no existe en el indice actual.")
        return issues

    def _local_import_issues(self, pending_patch: PendingPatch) -> list[str]:
        issues: list[str] = []
        known_modules = self._known_local_modules()
        proposed_modules = {
            self._module_name_from_path(change.path)
            for change in pending_patch.changes
            if self._module_name_from_path(change.path)
        }
        known_modules.update(proposed_modules)

        for change in pending_patch.changes:
            if not change.path.endswith(".py"):
                continue
            try:
                tree = ast.parse(change.content)
            except SyntaxError as exc:
                issues.append(f"El codigo propuesto para {change.path} no parsea en Python: {exc.msg}.")
                continue
            for node in ast.walk(tree):
                module_name = ""
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        module_name = alias.name
                        issue = self._check_local_module(module_name, known_modules)
                        if issue:
                            issues.append(issue)
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    module_name = node.module or ""
                    issue = self._check_local_module(module_name, known_modules)
                    if issue:
                        issues.append(issue)
        return issues

    def _check_local_module(self, module_name: str, known_modules: set[str]) -> str:
        if not module_name:
            return ""
        top_level = module_name.split(".", 1)[0]
        local_roots = {module.split(".", 1)[0] for module in known_modules}
        if top_level not in local_roots:
            return ""
        if module_name not in known_modules and f"{module_name}.__init__" not in known_modules:
            return f"Import local no resuelto en el codigo generado: {module_name}."
        return ""

    def _known_local_modules(self) -> set[str]:
        modules: set[str] = set()
        for entry in self.inventory.snapshot.files:
            module_name = self._module_name_from_path(entry.path)
            if module_name:
                modules.add(module_name)
        return modules

    @staticmethod
    def _module_name_from_path(path: str) -> str:
        normalized = path.replace("\\", "/")
        if not normalized.endswith(".py"):
            return ""
        if normalized.endswith("/__init__.py"):
            normalized = normalized[: -len("/__init__.py")]
        elif normalized == "__init__.py":
            return ""
        else:
            normalized = normalized[:-3]
        return normalized.replace("/", ".").strip(".")

    @staticmethod
    def _unverified_action_claims(response: str) -> list[str]:
        lowered = response.lower()
        tokens = [
            "ya ejecut",
            "he ejecut",
            "acabo de ejecutar",
            "ya modifiqu",
            "he modificado",
            "ya apliqu",
            "he aplicado",
            "cree el archivo",
            "he creado el archivo",
        ]
        if any(token in lowered for token in tokens):
            return ["La respuesta afirma acciones aplicadas o ejecutadas sin verificacion explicita."]
        return []

    @staticmethod
    def _instruction_coverage_issues(user_input: str, response: str) -> list[str]:
        raw_parts = re.split(r"\n+|;| y luego | luego | despues |, ", user_input, flags=re.IGNORECASE)
        parts = [part.strip() for part in raw_parts if len(part.strip()) >= 18]
        if len(parts) < 2:
            return []

        response_lower = response.lower()
        missing = 0
        for part in parts[:4]:
            keywords = [
                token
                for token in re.findall(r"[a-záéíóúñ_][a-záéíóúñ0-9_.-]{2,}", part.lower())
                if token not in {"para", "este", "esta", "luego", "despues", "modulo", "archivo"}
            ]
            if not keywords:
                continue
            if not any(token in response_lower for token in keywords[:4]):
                missing += 1
        if missing:
            return ["La respuesta no cubre de forma clara todas las partes relevantes de la instruccion."]
        return []

    def _grounding_issues(self, response: str, allowed_paths: tuple[str, ...]) -> list[str]:
        if not allowed_paths:
            return []
        cited = self._extract_cited_paths(response)
        unsupported = [path for path in cited if not self._path_matches_any(path, allowed_paths)]
        if unsupported:
            shown = ", ".join(unsupported[:5])
            return [f"La revision cita ruta(s) no recuperadas en la evidencia local: {shown}."]
        if not self._has_concrete_file_backed_finding(response, allowed_paths):
            return self._unsupported_file_claim_issues(response, allowed_paths)
        return []

    @staticmethod
    def _extract_cited_paths(response: str) -> list[str]:
        return extract_evidence_paths(response)

    @staticmethod
    def _normalize_path(path: str) -> str:
        return path.replace("\\", "/").lower().strip("/")

    def _path_matches_any(self, path: str, allowed_paths: tuple[str, ...]) -> bool:
        normalized = self._normalize_path(path)
        for allowed in allowed_paths:
            if normalized == self._normalize_path(allowed):
                return True
            if self._normalize_path(allowed).endswith(normalized):
                return True
            if normalized.endswith(self._normalize_path(allowed)):
                return True
        return False

    def _has_concrete_file_backed_finding(self, response: str, allowed_paths: tuple[str, ...]) -> bool:
        cited = self._extract_cited_paths(response)
        return bool(cited) and all(self._path_matches_any(p, allowed_paths) for p in cited)

    @staticmethod
    def _unsupported_file_claim_issues(response: str, allowed_paths: tuple[str, ...]) -> list[str]:
        if not allowed_paths:
            return []
        lowered = response.lower()
        generic_claims = [
            "en el archivo",
            "en la funcion",
            "en el modulo",
            "el codigo de",
            "segun el codigo",
        ]
        for claim in generic_claims:
            if claim in lowered:
                return [
                    "La revision contiene hallazgos genericos sin citar archivos concretos de la evidencia recuperada."
                ]
        return []

    @staticmethod
    def _looks_like_generation_request(user_input: str) -> bool:
        lowered = user_input.lower()
        return any(
            token in lowered for token in ["genera", "crea", "implementa", "escribe el codigo", "write", "generate"]
        )

    @staticmethod
    def _free_code_generation_issues(response: str) -> list[str]:
        blocks = re.findall(r"```[^\n]*\n(.*?)```", response, re.DOTALL)
        long_blocks = [b for b in blocks if len(b.strip().splitlines()) > 15]
        if long_blocks:
            return [
                "La revision incluye bloques de codigo generados extensos sin anclarlos a un archivo especifico del repo."
            ]
        return []

    def _validate_review_structure(
        self, response: str, structured_review, *, profile: ValidationProfile | None = None
    ) -> list[str]:
        if structured_review is not None:
            issues: list[str] = []
            if not structured_review.findings:
                issues.append("Revision estructurada sin hallazgos.")
            if not structured_review.evidence:
                issues.append("Revision estructurada sin evidencia.")
            if not structured_review.tests_or_validation:
                issues.append("Revision estructurada sin pasos de validacion.")
            for finding in structured_review.findings:
                if not finding.path.strip():
                    issues.append("Hay un hallazgo estructurado sin `path`.")
                    continue
                try:
                    self.project_context.resolve_path(finding.path)
                except ValueError:
                    issues.append(f"La evidencia de revision sale del proyecto activo: {finding.path}.")
            return issues
        issues = []
        lowered = response.lower()
        if "riesgo" not in lowered and "problema" not in lowered:
            issues.append("Revision tecnica sin seccion de riesgos o problemas identificados.")
        if not any(keyword in lowered for keyword in ("prueba", "test", "verificar", "validar", "validacion")):
            issues.append("Revision tecnica sin mencion de cobertura de tests o validacion.")
        has_evidence = (
            bool(extract_evidence_paths(response)) if profile else bool(re.search(r"[\w./\\-]+\.py(?::\d+)?", response))
        )
        if (profile is None or profile.requires_file_evidence) and not has_evidence:
            issues.append("Revision tecnica sin evidencia de archivo o linea especifica.")
        return issues
