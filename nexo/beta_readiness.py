from __future__ import annotations

import fnmatch
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.data_paths import DATA_DIR_NAME

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

from nexo.context_items import AttachmentResolver, ContextItemStore
from nexo.diff_view import build_diff_view
from nexo.execution_isolation import ExecutionIsolation
from nexo.git_workflow import (
    CloudGitHubProvider,
    FakeGitHubProvider,
    GitApprovalRequired,
    GitWorkflowDispatcher,
    PullRequestDraft,
)
from nexo.http_contracts import HTTP_CONTRACT_NAME, HTTP_CONTRACT_VERSION, HTTP_STABLE_ENDPOINTS
from nexo.jobs import JobStatus, utc_now
from nexo.mcp_adapter import McpAdapter
from nexo.network_policy import NetworkPolicy
from nexo.operational_memory import OperationalMemory
from nexo.patcher import PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.redaction import contains_secret, redact_sensitive_text
from nexo.storage import atomic_write_json, atomic_write_text
from nexo.web_tools import WebToolRunner

BetaStatus = str
PASS: BetaStatus = "PASS"
WARN: BetaStatus = "WARN"
FAIL: BetaStatus = "FAIL"
SKIP: BetaStatus = "SKIP"

_SOURCE_PACKAGE_DATA_FILES = (
    "nexo/defaults/models.yaml",
    "nexo/defaults/risk_policy.default.yaml",
    "nexo/license_public_keys.json",
)


@dataclass(frozen=True)
class BetaCheck:
    name: str
    status: BetaStatus
    message: str
    detail: str = ""
    optional: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "message": self.message,
            "detail": self.detail,
            "optional": self.optional,
        }


@dataclass(frozen=True)
class BetaCheckReport:
    checks: tuple[BetaCheck, ...]
    generated_at: str
    json_path: str = ""
    markdown_path: str = ""
    report_name: str = "nexo.beta_check"
    title: str = "Nexo Beta Check"
    default_strict: bool = False

    @property
    def fail_count(self) -> int:
        return sum(1 for check in self.checks if check.status == FAIL)

    @property
    def warn_count(self) -> int:
        return sum(1 for check in self.checks if check.status == WARN)

    @property
    def blocking_warn_count(self) -> int:
        return sum(1 for check in self.checks if check.status == WARN and not check.optional)

    @property
    def status(self) -> str:
        if self.fail_count:
            return FAIL
        if self.warn_count:
            return WARN
        return PASS

    def exit_code_for(self, *, strict: bool = False) -> int:
        if self.fail_count:
            return 2
        if strict and self.blocking_warn_count:
            return 1
        return 0

    def default_exit_code(self) -> int:
        return self.exit_code_for(strict=self.default_strict)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.report_name,
            "status": self.status,
            "generated_at": self.generated_at,
            "exit_code": self.default_exit_code(),
            "strict_exit_code": self.exit_code_for(strict=True),
            "summary": {
                "pass": sum(1 for check in self.checks if check.status == PASS),
                "warn": self.warn_count,
                "blocking_warn": self.blocking_warn_count,
                "fail": self.fail_count,
                "skip": sum(1 for check in self.checks if check.status == SKIP),
            },
            "checks": [check.to_dict() for check in self.checks],
            "artifacts": {"json": self.json_path, "markdown": self.markdown_path},
        }

    def render_markdown(self) -> str:
        lines = [
            f"# {self.title}",
            "",
            f"- Status: **{self.status}**",
            f"- Generated: `{self.generated_at}`",
            "",
            "| Check | Status | Detail |",
            "| --- | --- | --- |",
        ]
        for check in self.checks:
            detail = (check.detail or check.message).replace("\n", " ")
            lines.append(f"| `{check.name}` | {check.status} | {detail} |")
        if self.json_path or self.markdown_path:
            lines.extend(["", "## Artifacts"])
            if self.json_path:
                lines.append(f"- JSON: `{self.json_path}`")
            if self.markdown_path:
                lines.append(f"- Markdown: `{self.markdown_path}`")
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class DemoReport:
    status: str
    decision: str
    root: str
    report_path: str
    payload: dict[str, object]

    @property
    def exit_code(self) -> int:
        return 0

    def to_dict(self) -> dict[str, object]:
        return {
            "name": "nexo.demo",
            "status": self.status,
            "decision": self.decision,
            "exit_code": self.exit_code,
            "exit_code_semantics": {
                "0": "flujo demo ejecutado correctamente; decision=reject tambien sale 0",
                "non_zero": "fallo del flujo CLI/demo antes de generar reporte",
            },
            "root": self.root,
            "report_path": self.report_path,
            "payload": self.payload,
        }

    def render_markdown(self) -> str:
        lines = [
            "# Nexo Demo",
            "",
            f"- Status: **{self.status}**",
            f"- Decision: `{self.decision}`",
            f"- Root: `{self.root}`",
            "",
            "## Flow",
        ]
        for item in _string_list(self.payload.get("flow")):
            lines.append(f"- {item}")
        diff = _dict_payload(self.payload.get("diff"))
        if diff:
            counts = _diff_counts(diff)
            lines.extend(
                [
                    "",
                    "## Diff",
                    f"- Files: `{counts['files']}`",
                    f"- Additions: `{counts['additions']}`",
                    f"- Deletions: `{counts['deletions']}`",
                ]
            )
        return "\n".join(lines) + "\n"


def _run_readiness_check(
    *,
    project_root: Path,
    data_dir: Path,
    out_dir: Path | None = None,
    doctor_report: object | None = None,
    nexo_root: Path | None = None,
    default_dir_name: str,
    artifact_stem: str,
    report_name: str,
    title: str,
    default_strict: bool,
) -> BetaCheckReport:
    out = (out_dir or (project_root / ".test_tmp" / default_dir_name)).resolve()
    out.mkdir(parents=True, exist_ok=True)
    distribution_root = (nexo_root or nexo_distribution_root()).resolve()
    checks = [
        _doctor_check(doctor_report),
        _http_contract_check(),
        _sandbox_check(),
        _local_model_check(),
        _mcp_smoke_check(),
        _redaction_check(),
        _web_docs_check(data_dir=out),
        _github_check(),
        _desktop_check(distribution_root),
        _extras_check(project_root),
        _packaging_check(distribution_root),
        _ollama_optional_check(),
    ]
    generated = utc_now()
    report = BetaCheckReport(
        checks=tuple(checks),
        generated_at=generated,
        report_name=report_name,
        title=title,
        default_strict=default_strict,
    )
    json_path = out / f"{artifact_stem}.json"
    md_path = out / f"{artifact_stem}.md"
    payload = report.to_dict()
    payload["artifacts"] = {"json": str(json_path), "markdown": str(md_path)}
    atomic_write_json(json_path, payload, redact=True)
    report = BetaCheckReport(
        checks=tuple(checks),
        generated_at=generated,
        json_path=str(json_path),
        markdown_path=str(md_path),
        report_name=report_name,
        title=title,
        default_strict=default_strict,
    )
    atomic_write_text(md_path, report.render_markdown())
    return report


def run_beta_check(
    *,
    project_root: Path,
    data_dir: Path,
    out_dir: Path | None = None,
    doctor_report: object | None = None,
    nexo_root: Path | None = None,
    strict_exit_code: bool | None = None,
) -> BetaCheckReport:
    return _run_readiness_check(
        project_root=project_root,
        data_dir=data_dir,
        out_dir=out_dir,
        doctor_report=doctor_report,
        nexo_root=nexo_root,
        default_dir_name="beta-check",
        artifact_stem="beta-check",
        report_name="nexo.beta_check",
        title="Nexo Beta Check",
        default_strict=False if strict_exit_code is None else strict_exit_code,
    )


def run_product_check(
    *,
    project_root: Path,
    data_dir: Path,
    out_dir: Path | None = None,
    doctor_report: object | None = None,
    nexo_root: Path | None = None,
    strict_exit_code: bool | None = None,
) -> BetaCheckReport:
    return _run_readiness_check(
        project_root=project_root,
        data_dir=data_dir,
        out_dir=out_dir,
        doctor_report=doctor_report,
        nexo_root=nexo_root,
        default_dir_name="product-check",
        artifact_stem="product-check",
        report_name="nexo.product_check",
        title="Nexo Product Check",
        default_strict=True if strict_exit_code is None else strict_exit_code,
    )


def run_demo(*, project_root: Path, out_dir: Path | None = None, decision: str = "approve") -> DemoReport:
    decision = decision.strip().lower() or "approve"
    if decision not in {"approve", "reject"}:
        raise ValueError("decision debe ser approve o reject")
    root = (out_dir or (project_root / ".test_tmp" / "nexo-demo" / f"run-{uuid4().hex[:8]}")).resolve()
    fixture = root / "fixture_repo"
    fixture.mkdir(parents=True, exist_ok=True)
    (fixture / ".git").mkdir(exist_ok=True)
    (fixture / "README.md").write_text("# Demo fixture\n\nRepositorio local de prueba para Nexo.\n", encoding="utf-8")
    (fixture / "app.py").write_text('def greet(name: str) -> str:\n    return f"hola {name}"\n', encoding="utf-8")

    ctx = ProjectContextManager(fixture, DATA_DIR_NAME)
    store = ContextItemStore(ctx.profile.data_dir)
    context_item = store.append(AttachmentResolver(ctx).resolve_file("app.py", turn_id="demo", origin="user_attach"))

    from nexo.agent_runtime import AgentRuntime
    from nexo.event_bus import EventBus

    runtime = AgentRuntime.for_project(
        project_root=fixture,
        data_dir=ctx.profile.data_dir,
        event_bus=EventBus.for_data_dir(ctx.profile.data_dir),
        operational_memory=OperationalMemory.for_data_dir(ctx.profile.data_dir),
    )
    job = runtime.create_job(
        kind="patch",
        objective="Pulir saludo del fixture demo",
        input_query="Actualiza greet para devolver un saludo mas claro.",
        requires_approval=True,
        affected_paths=("app.py",),
        artifacts={
            "context_item_ids": [context_item.id],
            "context_preview": context_item.sanitized_preview,
            "demo": True,
        },
    )

    patch = PendingPatch(
        changes=(
            ProposedFileChange(
                path="app.py",
                content='def greet(name: str) -> str:\n    return f"Hola, {name}. Nexo demo OK."\n',
                language="python",
                reason="Cambio pequeno y revisable para demostrar diff/aprobacion.",
            ),
        ),
        origin_request=job.input_query,
        risk_class="FILE_WRITE",
        confirmation_policy="confirm",
        safety_reasons=("fixture local", "un archivo", "sin red", "sin secretos"),
    )
    patcher = RepoPatcher(ctx)
    preview = patcher.preview(patch)
    job = job.transition_to(JobStatus.PLANNING.value, reason="demo: plan listo")
    job = job.with_runtime_payload(
        pending_patch=patch.to_dict(),
        artifacts={
            "proposed_patch": patch.to_dict(),
            "safe_diff_patch": preview,
            "expected_tests": ["python -m pytest -q"],
        },
    )
    job = job.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="demo: diff requiere aprobacion")
    runtime.job_store.update(job)
    diff_view = build_diff_view(job, project_context=ctx)

    flow = [
        f"mission_created:{job.job_id}",
        f"context_attached:{context_item.id}",
        "diff_proposed:app.py",
        f"approval_decision:{decision}",
    ]
    apply_payload: dict[str, object] = {"applied": False}
    if decision == "approve":
        applied = patcher.apply(patch, owner_job_id=job.job_id)
        apply_payload = {
            "applied": True,
            "applied_paths": list(applied.applied_paths),
            "created_paths": list(applied.created_paths),
            "updated_paths": list(applied.updated_paths),
        }
        job = job.transition_to(JobStatus.RUNNING.value, reason="demo: aprobado")
        job = job.transition_to(JobStatus.VALIDATING.value, reason="demo: validacion sintetica")
        job = job.transition_to(JobStatus.COMPLETED.value, reason="demo: completado")
        job = job.with_runtime_payload(final_result="Demo aprobada y patch aplicado en fixture.")
        flow.append("patch_applied:app.py")
    else:
        job = job.transition_to(JobStatus.CANCELLED.value, reason="demo: rechazado por operador")
        job = job.with_runtime_payload(final_result="Demo rechazada sin tocar el fixture.")
        flow.append("patch_rejected:no_files_changed")
    runtime.job_store.update(job)

    payload = {
        "flow": flow,
        "job": {
            "job_id": job.job_id,
            "status": job.status,
            "requires_approval": job.requires_approval,
            "affected_paths": list(job.affected_paths),
        },
        "context_item": context_item.to_dict(),
        "diff": diff_view,
        "patch_result": apply_payload,
        "report_generated_at": utc_now(),
    }
    report = DemoReport(
        status="ok",
        decision=decision,
        root=str(root),
        report_path=str(root / "demo-report.md"),
        payload=payload,
    )
    atomic_write_json(root / "demo-report.json", report.to_dict(), redact=True)
    atomic_write_text(root / "demo-report.md", report.render_markdown())
    return report


def _doctor_check(doctor_report: object | None) -> BetaCheck:
    if doctor_report is None:
        return BetaCheck("doctor", SKIP, "doctor no ejecutado", optional=True)
    to_dict = getattr(doctor_report, "to_dict", None)
    payload = _dict_payload(to_dict() if callable(to_dict) else {})
    status = str(payload.get("status", "WARN"))
    if status == "FAIL":
        return BetaCheck("doctor", FAIL, "doctor reporta fallos", json.dumps(payload.get("summary", {})))
    if status == "WARN":
        return BetaCheck("doctor", WARN, "doctor utilizable con advertencias", json.dumps(payload.get("summary", {})))
    return BetaCheck("doctor", PASS, "doctor OK", json.dumps(payload.get("summary", {})))


def _http_contract_check() -> BetaCheck:
    domains = sorted({str(item.get("domain", "")) for item in HTTP_STABLE_ENDPOINTS})
    required = {"runtime", "approvals", "context", "diagnostics", "models", "tools"}
    missing = sorted(required - set(domains))
    if missing:
        return BetaCheck("http_contract", FAIL, "contrato HTTP incompleto", ", ".join(missing))
    return BetaCheck(
        "http_contract",
        PASS,
        "contrato HTTP estable declarado",
        f"{HTTP_CONTRACT_NAME}@{HTTP_CONTRACT_VERSION}; endpoints={len(HTTP_STABLE_ENDPOINTS)}",
    )


def _sandbox_check() -> BetaCheck:
    iso = ExecutionIsolation.detect()
    payload = iso.to_dict()
    if iso.can_execute_untrusted:
        return BetaCheck("sandbox", PASS, "sandbox real disponible", json.dumps(payload, ensure_ascii=False))
    return BetaCheck(
        "sandbox",
        WARN,
        "sandbox real no disponible; untrusted_repo queda fail-closed",
        json.dumps(payload, ensure_ascii=False),
        optional=True,
    )


def _local_model_check() -> BetaCheck:
    # Igual que nexo/config.py: solo NEXO_* abre la nube; un alias CHATBOT_* no.
    allow_cloud = os.getenv("NEXO_ALLOW_CLOUD_FALLBACK", "0") == "1"
    ask_before = os.getenv("NEXO_ASK_BEFORE_CLOUD", "1") != "0"
    privacy = os.getenv("NEXO_MODEL_PRIVACY_MODE", "local_first")
    if allow_cloud:
        return BetaCheck("local_model_config", FAIL, "cloud fallback activo por env", "NEXO_ALLOW_CLOUD_FALLBACK=1")
    if not ask_before:
        return BetaCheck("local_model_config", FAIL, "cloud no exige confirmacion", "NEXO_ASK_BEFORE_CLOUD=0")
    return BetaCheck("local_model_config", PASS, "configuracion local-first", f"privacy={privacy}")


def _mcp_smoke_check() -> BetaCheck:
    disabled = McpAdapter(tool_registry=None, enabled=False)
    enabled = McpAdapter(tool_registry=None, enabled=True)
    if disabled.call_tool("read_file").status != "disabled":
        return BetaCheck("mcp_smoke", FAIL, "MCP disabled no bloquea")
    if enabled.list_tools() != ():
        return BetaCheck("mcp_smoke", FAIL, "MCP anuncia tools sin registry")
    return BetaCheck("mcp_smoke", PASS, "MCP disabled/enabled smoke OK")


def _redaction_check() -> BetaCheck:
    raw_token = "ghp_abcdefghijklmnop1234567890"
    secret = f"token={raw_token}"
    redacted = redact_sensitive_text(secret)
    if raw_token in redacted or "ghp_" in redacted:
        return BetaCheck("redaction", FAIL, "redaccion no removio token sintetico")
    if not contains_secret(secret):
        return BetaCheck("redaction", FAIL, "detector no reconocio token sintetico")
    return BetaCheck("redaction", PASS, "redaccion antes de persistir OK", redacted)


def _web_docs_check(*, data_dir: Path) -> BetaCheck:
    runner = WebToolRunner(
        data_dir=data_dir,
        policy=NetworkPolicy(allow_docs="ask", official_docs_only=True),
        fetcher=lambda url: "Official docs body token=ghp_abcdefghijklmnop1234567890",
    )
    blocked = runner.run("docs_fetch", url="https://docs.python.org/3/library/json.html")
    ok = runner.run(
        "docs_fetch",
        url="https://docs.python.org/3/library/json.html",
        approved=True,
        approval_id="beta-docs",
        purpose="beta-check docs smoke",
    )
    if blocked.status != "needs_approval":
        return BetaCheck("web_docs", FAIL, "docs_fetch no pidio aprobacion")
    if not ok.ok or not ok.audit_logged or not ok.citations:
        return BetaCheck("web_docs", FAIL, "docs_fetch aprobado no genero audit/citas", json.dumps(ok.to_dict()))
    if "ghp_" in json.dumps(ok.to_dict()):
        return BetaCheck("web_docs", FAIL, "docs_fetch filtro secreto")
    return BetaCheck(
        "web_docs",
        PASS,
        "web/docs opt-in con citas y audit OK (red por conversacion con /web, apagada por defecto)",
        json.dumps(ok.to_dict()),
    )


def _github_check() -> BetaCheck:
    fake = FakeGitHubProvider()
    dispatcher = GitWorkflowDispatcher(fake)
    try:
        dispatcher.read_context_item("pulls/1", approved=False)
        return BetaCheck("github_connector", FAIL, "lectura remota paso sin aprobacion")
    except GitApprovalRequired:
        pass
    item = dispatcher.read_context_item("pulls/1", approved=True)
    pr = dispatcher.create_pull_request(PullRequestDraft(title="Demo", body="Body", head="demo"), approved=True)
    cloud = GitWorkflowDispatcher(CloudGitHubProvider()).create_pull_request(
        PullRequestDraft(title="Demo", body="Body", head="demo"),
        approved=True,
    )
    if item.trust_level != "external" or pr.get("status") != "created" or cloud.get("status") != "blocked":
        return BetaCheck("github_connector", FAIL, "GitHub connector smoke inconsistente")
    return BetaCheck("github_connector", PASS, "GitHub fake OK y cloud bloqueado por defecto")


def nexo_distribution_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _packaging_check(nexo_root: Path | None = None) -> BetaCheck:
    root = (nexo_root or nexo_distribution_root()).resolve()
    if not _running_from_source_tree(root):
        return _installed_packaging_check()

    pyproject = root / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8", errors="replace")
    has_script = 'nexo = "nexo.cli:main"' in text
    has_build = importlib.util.find_spec("build") is not None
    if not has_script:
        return BetaCheck("packaging", FAIL, "entrypoint nexo no declarado")
    missing_source_data = [rel for rel in _SOURCE_PACKAGE_DATA_FILES if not (root / rel).is_file()]
    if missing_source_data:
        return BetaCheck("packaging", FAIL, "package data fuente faltante", ", ".join(missing_source_data))
    missing_metadata = _missing_source_package_data_declarations(text)
    if missing_metadata:
        return BetaCheck("packaging", FAIL, "package data no declarado en pyproject", ", ".join(missing_metadata))
    if not has_build:
        return BetaCheck(
            "packaging",
            WARN,
            "metadata/defaults fuente OK; modulo build no disponible; wheel cubierto por gate build/test",
            optional=True,
        )
    return BetaCheck("packaging", PASS, "metadata/defaults fuente OK; wheel cubierto por gate build/test")


def _extras_check(project_root: Path) -> BetaCheck:
    """Check installed optional bundles without making them part of the core."""
    try:
        from nexo.extras import ExtraManager

        records = ExtraManager(project_root).list_installed()
    except (ImportError, OSError, ValueError) as exc:
        return BetaCheck("extras", FAIL, "catalogo de extras no disponible", str(exc))
    tampered = [record.manifest.extra_id for record in records if record.status != "installed"]
    if tampered:
        return BetaCheck("extras", FAIL, "integridad de extras comprometida", ", ".join(tampered))
    if not records:
        return BetaCheck("extras", PASS, "no hay extras instalados; core independiente", optional=True)
    return BetaCheck(
        "extras",
        PASS,
        "extras instalados con integridad verificada",
        ", ".join(record.manifest.extra_id for record in records),
    )


def _missing_source_package_data_declarations(pyproject_text: str) -> list[str]:
    patterns_by_package = _source_package_data_patterns(pyproject_text)
    return [rel for rel in _SOURCE_PACKAGE_DATA_FILES if not _package_data_patterns_include(rel, patterns_by_package)]


def _source_package_data_patterns(pyproject_text: str) -> dict[str, tuple[str, ...]]:
    if tomllib is not None:
        try:
            payload = tomllib.loads(pyproject_text)
        except tomllib.TOMLDecodeError:
            return {}
        package_data = _dict_payload(
            _dict_payload(_dict_payload(payload.get("tool")).get("setuptools")).get("package-data")
        )
        return {
            str(package): tuple(str(pattern) for pattern in patterns)
            for package, patterns in package_data.items()
            if isinstance(patterns, list)
        }
    return _fallback_source_package_data_patterns(pyproject_text)


def _fallback_source_package_data_patterns(pyproject_text: str) -> dict[str, tuple[str, ...]]:
    patterns_by_package: dict[str, tuple[str, ...]] = {}
    in_package_data = False
    for raw_line in pyproject_text.splitlines():
        line = raw_line.split("#", maxsplit=1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_package_data = line == "[tool.setuptools.package-data]"
            continue
        if not in_package_data or "=" not in line:
            continue
        package, raw_patterns = line.split("=", maxsplit=1)
        patterns_by_package[package.strip().strip("\"'")] = _parse_inline_toml_string_array(raw_patterns)
    return patterns_by_package


def _parse_inline_toml_string_array(raw_value: str) -> tuple[str, ...]:
    value = raw_value.strip()
    if not value.startswith("[") or "]" not in value:
        return ()
    inner = value[value.find("[") + 1 : value.rfind("]")]
    patterns: list[str] = []
    for item in inner.split(","):
        pattern = item.strip().strip("\"'")
        if pattern:
            patterns.append(pattern)
    return tuple(patterns)


def _package_data_patterns_include(rel_path: str, patterns_by_package: dict[str, tuple[str, ...]]) -> bool:
    normalized = rel_path.replace("\\", "/")
    for package, patterns in patterns_by_package.items():
        package_prefix = package.replace(".", "/")
        if not normalized.startswith(f"{package_prefix}/"):
            continue
        package_rel = normalized[len(package_prefix) + 1 :]
        if any(fnmatch.fnmatchcase(package_rel, pattern.replace("\\", "/")) for pattern in patterns):
            return True
    return False


def _has_nexo_package_sources(root: Path) -> bool:
    return (root / "nexo" / "beta_readiness.py").exists()


def _running_from_source_tree(root: Path | None = None) -> bool:
    candidate = (root or nexo_distribution_root()).resolve()
    pyproject = candidate / "pyproject.toml"
    if not pyproject.exists():
        return False
    text = pyproject.read_text(encoding="utf-8", errors="replace")
    return 'name = "nexo-agent"' in text and _has_nexo_package_sources(candidate)


# "main:main" se acepta para instalaciones anteriores a F2.11.
_CLI_ENTRY_POINTS = frozenset({"nexo.cli:main", "main:main"})


def _installed_packaging_check() -> BetaCheck:
    try:
        distribution = importlib.metadata.distribution("nexo-agent")
    except importlib.metadata.PackageNotFoundError:
        return BetaCheck("packaging", FAIL, "pyproject.toml no existe y nexo-agent no esta instalado")

    entry_points = getattr(distribution, "entry_points", ())
    has_entry = any(
        getattr(entry, "group", "") == "console_scripts"
        and getattr(entry, "name", "") == "nexo"
        and str(getattr(entry, "value", "")).replace(" ", "") in _CLI_ENTRY_POINTS
        for entry in entry_points
    )
    if not has_entry:
        return BetaCheck("packaging", FAIL, "entrypoint nexo no declarado en metadata instalada")

    files = getattr(distribution, "files", None)
    if files is None:
        return BetaCheck("packaging", FAIL, "metadata instalada no expone RECORD/files")
    normalized_files = {str(item).replace("\\", "/") for item in files}
    required = {
        "nexo/cli.py",
        "nexo/defaults/models.yaml",
        "nexo/defaults/risk_policy.default.yaml",
        "nexo/license_public_keys.json",
    }
    missing = sorted(required.difference(normalized_files))
    if missing:
        return BetaCheck("packaging", FAIL, "package data faltante en wheel instalado", ", ".join(missing))

    version = str(getattr(distribution, "version", "") or "desconocida")
    return BetaCheck("packaging", PASS, f"paquete instalado nexo-agent {version}; entrypoint y defaults OK")


def _desktop_check(nexo_root: Path | None = None) -> BetaCheck:
    project_root = (nexo_root or nexo_distribution_root()).resolve()
    desktop = project_root / "desktop"
    if not desktop.exists():
        return BetaCheck(
            "desktop",
            WARN,
            "Desktop no verificado; fuente Desktop no incluida en este entorno Python",
            "No se puede declarar Desktop cerrado desde un wheel Python sin fuentes Desktop.",
        )

    required = [
        "package.json",
        "package-lock.json",
        "electron-builder.yml",
        "assets/brand/nexo-mark.svg",
        "assets/brand/generated/manifest.json",
        "assets/brand/generated/nexo.ico",
        "assets/brand/generated/nexo.icns",
        "assets/brand/generated/nexo.png",
        "assets/brand/generated/linux/512x512.png",
        "src/main/main.ts",
        "src/main/sidecar.ts",
        "src/main/spawnConfig.ts",
        "src/preload/preload.ts",
        "src/renderer/App.tsx",
        "src/renderer/screens/DiagnosticsScreen.tsx",
    ]
    missing = [item for item in required if not (desktop / item).exists()]
    if missing:
        return BetaCheck("desktop", FAIL, "Desktop incompleto", ", ".join(missing))

    required_scripts = [
        "build_desktop_dist.py",
        "build_desktop_sidecar.py",
        "desktop_signing.py",
        "generate_desktop_brand.py",
    ]
    missing_scripts = [script for script in required_scripts if not (project_root / "scripts" / script).exists()]
    if missing_scripts:
        return BetaCheck("desktop", FAIL, "scripts Desktop incompletos", ", ".join(missing_scripts))

    dist_script_text = (project_root / "scripts" / "build_desktop_dist.py").read_text(
        encoding="utf-8",
        errors="replace",
    )
    for expected in (
        "release-dev",
        "release_artifacts",
        "sign_windows_files",
        "assert_signing_ready",
        "generate_brand_assets",
    ):
        if expected not in dist_script_text:
            return BetaCheck("desktop", FAIL, "wrapper Desktop no endurece release/dev/signing", expected)

    package_text = (desktop / "package.json").read_text(encoding="utf-8", errors="replace")
    for expected in (
        '"build:sidecar"',
        '"brand:generate"',
        '"dist"',
        '"dist:dir"',
        '"dist:dev"',
        '"dist:dir:dev"',
        '"signing:readiness"',
        '"verify:signatures"',
        "--require-signed",
        "--unsigned-dev",
    ):
        if expected not in package_text:
            return BetaCheck("desktop", FAIL, "scripts de build Desktop incompletos", expected)

    builder_text = (desktop / "electron-builder.yml").read_text(encoding="utf-8", errors="replace")
    for expected in (
        "buildResources: assets/brand/generated",
        "icon: nexo.ico",
        "icon: nexo.icns",
        "icon: linux",
        "forceCodeSigning: true",
        "signAndEditExecutable: true",
        "- .dll",
        "- .node",
        "signingHashAlgorithms:",
    ):
        if expected not in builder_text:
            return BetaCheck("desktop", FAIL, "firma Desktop no es gate obligatorio", expected)

    if "rfc3161TimeStampServer:" not in builder_text and "timeStampServer:" not in builder_text:
        return BetaCheck("desktop", FAIL, "firma Desktop no es gate obligatorio", "timestamp server")

    if "forceCodeSigning: false" in builder_text or "signAndEditExecutable: false" in builder_text:
        return BetaCheck("desktop", FAIL, "firma Desktop desactivada en release")

    platform_dir = "win" if sys.platform.startswith("win") else "mac" if sys.platform == "darwin" else "linux"
    binary_name = "nexo-bridge.exe" if sys.platform.startswith("win") else "nexo-bridge"
    binary = desktop / "resources" / "bin" / platform_dir / binary_name
    if not binary.exists():
        return BetaCheck(
            "desktop",
            WARN,
            "Desktop fuente OK; sidecar congelado aun no generado para esta plataforma",
            f"ejecuta: cd desktop && npm run build:sidecar ({binary})",
        )

    if sys.platform.startswith("win"):
        release_dir = desktop / "release"
        has_release = (release_dir / "win-unpacked").exists() or any(release_dir.glob("Nexo Desktop-*-*.exe"))
        verifier = project_root / "scripts" / "desktop_signing.py"
        if not has_release:
            readiness_detail = _desktop_signing_readiness_detail(verifier)
            detail = "ejecuta: cd desktop && npm run dist && npm run verify:signatures"
            if readiness_detail:
                detail = f"{detail}; {readiness_detail}"
            return BetaCheck(
                "desktop",
                WARN,
                "Desktop fuente OK; release firmado aun no generado",
                detail,
            )
        completed = subprocess.run(
            [sys.executable, str(verifier), "verify", "--release-dir", str(release_dir)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            return BetaCheck("desktop", FAIL, "release Desktop no esta firmado/confiable", detail)

    return BetaCheck("desktop", PASS, "Desktop fuente y sidecar congelado disponibles", str(binary))


def _desktop_signing_readiness_detail(verifier: Path) -> str:
    try:
        completed = subprocess.run(
            [sys.executable, str(verifier), "readiness"],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"signing readiness no ejecutado: {exc}"
    detail = (completed.stderr or completed.stdout).strip()
    if not detail:
        return ""
    if completed.returncode == 0:
        return f"signing readiness OK: {detail}"
    return f"signing readiness no listo: {detail}"


def _ollama_optional_check() -> BetaCheck:
    if shutil.which("ollama") is None:
        return BetaCheck("ollama_smoke", SKIP, "Ollama no instalado; smoke live omitido", optional=True)
    return BetaCheck("ollama_smoke", PASS, "Ollama CLI detectado; smoke live opcional disponible")


def _dict_payload(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _string_list(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return []


def _diff_counts(diff: dict[str, Any]) -> dict[str, int]:
    summary = _dict_payload(diff.get("summary"))
    return {
        "files": int(summary.get("files", 0) or 0),
        "additions": int(summary.get("additions", 0) or 0),
        "deletions": int(summary.get("deletions", 0) or 0),
    }
