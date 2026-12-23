from __future__ import annotations

from dataclasses import dataclass

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.shell_runner import SafeShellRunner, ShellExecutionResult
from nexo.validator import ResponseValidator, ValidationResult


@dataclass(frozen=True)
class StructuralVerification:
    status: str
    issues: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.status == "PASS"


@dataclass(frozen=True)
class SemanticVerification:
    status: str
    attempted: bool
    command_text: str = ""
    detail: str = ""
    returncode: int = 0

    @property
    def passed(self) -> bool:
        return self.status == "PASS"


@dataclass(frozen=True)
class PostPatchReport:
    structural: StructuralVerification
    semantic: SemanticVerification

    @property
    def passed(self) -> bool:
        semantic_ok = True if not self.semantic.attempted else self.semantic.passed
        return self.structural.passed and semantic_ok


class PostPatchVerifier:
    def __init__(
        self,
        *,
        inventory: ProjectInventory,
        validator: ResponseValidator,
        shell_runner: SafeShellRunner,
        activity_logger: ActivityLogger,
    ) -> None:
        self.inventory = inventory
        self.validator = validator
        self.shell_runner = shell_runner
        self.activity_logger = activity_logger

    def verify(self, *, applied_paths: tuple[str, ...]) -> PostPatchReport:
        self.inventory.refresh(force=True, paths=applied_paths)
        structural = self._verify_structural(applied_paths)
        if not structural.passed:
            return PostPatchReport(
                structural=structural,
                semantic=SemanticVerification(
                    status="SKIP",
                    attempted=False,
                    detail="Se omitieron los tests porque la verificacion estructural fallo.",
                ),
            )
        semantic = self._verify_semantic()
        return PostPatchReport(structural=structural, semantic=semantic)

    def _verify_structural(self, applied_paths: tuple[str, ...]) -> StructuralVerification:
        allow_missing_paths = self._missing_applied_paths(applied_paths)
        result: ValidationResult = self.validator.validate_written_files(
            applied_paths,
            allow_missing_paths=allow_missing_paths,
        )
        if result.requires_revision:
            detail = "; ".join(result.issues[:5])
            self.activity_logger.warning(f"Verificacion estructural fallo: {detail}")
            return StructuralVerification(status="REVISE", issues=result.issues)
        self.activity_logger.info(
            "Verificacion estructural correcta para: " + ", ".join(applied_paths or ("sin archivos",))
        )
        return StructuralVerification(status="PASS")

    def _missing_applied_paths(self, applied_paths: tuple[str, ...]) -> tuple[str, ...]:
        missing: list[str] = []
        for path in applied_paths:
            try:
                target = self.validator.project_context.resolve_path(path)
            except ValueError:
                continue
            if not target.exists():
                missing.append(path)
        return tuple(missing)

    def _verify_semantic(self) -> SemanticVerification:
        action = self.shell_runner.prepare_internal_test_action()
        if not action:
            self.activity_logger.info("Verificacion semantica omitida: no se detecto una suite de tests local.")
            return SemanticVerification(
                status="SKIP",
                attempted=False,
                detail="No se detecto una suite de tests local para ejecutar automaticamente.",
            )

        if action.requires_confirmation or action.confirmation_policy not in {"", "auto_approve"}:
            # La politica exige aprobacion para ejecutar tests (perfil untrusted,
            # strict, read_only...): aprobar el patch no aprueba ejecutar el
            # codigo del repo. Mismo criterio que run_tests.
            self.activity_logger.warning(
                "Verificacion semantica omitida: ejecutar los tests requiere aprobacion "
                f"({action.risk_class}/{action.confirmation_policy})."
            )
            return SemanticVerification(
                status="SKIP",
                attempted=False,
                command_text=action.command_text,
                detail=(
                    "Los tests no se ejecutaron: la politica de riesgo exige aprobacion explicita. "
                    "Ejecuta run_tests para aprobarlos."
                ),
            )

        self.activity_logger.command("Ejecucion interna segura: " + " ".join(action.argv))
        result: ShellExecutionResult = self.shell_runner.execute(action)
        if result.returncode == 0:
            self.activity_logger.info("Tests automaticos post-patch completados correctamente.")
            return SemanticVerification(
                status="PASS",
                attempted=True,
                command_text=result.command_text,
                detail=result.render(1800),
                returncode=result.returncode,
            )
        self.activity_logger.warning(f"Tests automaticos post-patch fallaron con codigo {result.returncode}.")
        return SemanticVerification(
            status="FAIL",
            attempted=True,
            command_text=result.command_text,
            detail=result.render(1800),
            returncode=result.returncode,
        )
