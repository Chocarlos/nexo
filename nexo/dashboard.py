from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from nexo.job_memory import memory_from_job, modified_paths_from_memory
from nexo.jobs import JobStatus
from nexo.metrics import MetricsSnapshot
from nexo.mission_mode import mode_profile_for_objective
from nexo.mission_todo import progress_for_todos, todos_from_artifacts
from nexo.patch_snapshot_store import patch_snapshots_enabled
from nexo.redaction import redact_sensitive_text
from nexo.run_tree import build_run_tree_from_jobs

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime

JsonDict = dict[str, Any]


def _json_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


@dataclass(frozen=True)
class DashboardViewModel:
    generated_at: str
    project: JsonDict
    runtime_health: str
    status: JsonDict
    metrics: JsonDict
    kpi_cards: tuple[JsonDict, ...]
    active_mission: JsonDict
    mission_todos: tuple[JsonDict, ...]
    recent_missions: tuple[JsonDict, ...]
    active_missions: tuple[JsonDict, ...]
    pending_approvals: tuple[JsonDict, ...]
    recent_events: tuple[JsonDict, ...]
    tests: tuple[JsonDict, ...]
    files_risk: JsonDict
    reports: tuple[dict[str, str], ...]
    run_tree: JsonDict = field(default_factory=dict)
    code_graph: JsonDict = field(default_factory=dict)
    model_runtime: JsonDict = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> JsonDict:
        return {
            "generated_at": self.generated_at,
            "project": self.project,
            "runtime_health": self.runtime_health,
            "status": self.status,
            "metrics": self.metrics,
            "kpi_cards": list(self.kpi_cards),
            "active_mission": self.active_mission,
            "mission_todos": list(self.mission_todos),
            "recent_missions": list(self.recent_missions),
            "active_missions": list(self.active_missions),
            "pending_approvals": list(self.pending_approvals),
            "recent_events": list(self.recent_events),
            "tests": list(self.tests),
            "files_risk": self.files_risk,
            "reports": list(self.reports),
            "run_tree": self.run_tree,
            "code_graph": self.code_graph,
            "model_runtime": self.model_runtime,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_runtime(
        cls,
        runtime: AgentRuntime,
        *,
        metrics: MetricsSnapshot | None = None,
        project_name: str = "",
        workspace_path: str = "",
        project_root: Path | str | None = None,
        data_dir: Path | str | None = None,
        graph_snapshot: JsonDict | None = None,
    ) -> DashboardViewModel:
        """Punto unico de construccion del modelo de presentacion compartido.

        Cada superficie (web, HTTP, TUI) consume este mismo modelo en vez de
        llamar get_status()/list_jobs()/MetricsCollector por su cuenta, evitando
        drift entre superficies. Si no se pasa ``metrics``, se recolecta desde el
        ``data_dir`` del runtime.
        """
        resolved_data_dir = Path(data_dir) if data_dir is not None else runtime.job_store.jobs_dir.parent
        if metrics is None:
            from nexo.metrics import MetricsCollector

            metrics = MetricsCollector(data_dir=resolved_data_dir).collect()
        return DashboardBuilder(
            runtime=runtime,
            metrics=metrics,
            project_name=project_name or resolved_data_dir.name,
            workspace_path=workspace_path,
            project_root=project_root,
            data_dir=resolved_data_dir,
            graph_snapshot=graph_snapshot,
        ).build()


class DashboardBuilder:
    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        metrics: MetricsSnapshot,
        project_name: str = "",
        workspace_path: str = "",
        project_root: Path | str | None = None,
        data_dir: Path | str | None = None,
        graph_snapshot: JsonDict | None = None,
    ) -> None:
        self.runtime = runtime
        self.metrics = metrics
        self.project_name = project_name
        runtime_project_root = getattr(runtime, "project_root", None)
        runtime_data_dir = getattr(runtime, "data_dir", None)
        self.project_root = (
            Path(project_root).resolve()
            if project_root is not None
            else Path(runtime_project_root).resolve()
            if runtime_project_root is not None
            else None
        )
        self.data_dir = (
            Path(data_dir).resolve()
            if data_dir is not None
            else Path(runtime_data_dir).resolve()
            if runtime_data_dir is not None
            else runtime.job_store.jobs_dir.parent.resolve()
        )
        self.workspace_path = workspace_path or (str(self.project_root) if self.project_root is not None else "")
        self.graph_snapshot = graph_snapshot or {}

    def build(self) -> DashboardViewModel:
        jobs = tuple(sorted(self.runtime.list_jobs(), key=lambda item: item.updated_at, reverse=True))
        status = self.runtime.get_status().to_dict()
        metrics = self.metrics.to_dict()
        active_statuses = {
            JobStatus.QUEUED.value,
            JobStatus.PLANNING.value,
            JobStatus.AWAITING_APPROVAL.value,
            JobStatus.RUNNING.value,
            JobStatus.VALIDATING.value,
            JobStatus.REPAIRING.value,
            JobStatus.BLOCKED.value,
        }
        active_jobs = tuple(job for job in jobs if job.status in active_statuses)
        active_job = self._active_job(jobs)
        active_row = _mission_row(active_job) if active_job else {}
        active_todos: tuple[object, ...] = tuple(active_row.get("todos", ()) or ())
        warnings = tuple(_warnings_for(jobs, metrics, status))
        return DashboardViewModel(
            generated_at=_now(),
            project={
                "name": self.project_name or "Nexo project",
                "workspace": self.workspace_path,
                "data_dir": str(self.data_dir),
            },
            runtime_health=_runtime_health(active_jobs, metrics, status),
            status=status,
            metrics=metrics,
            kpi_cards=_kpi_cards(metrics),
            active_mission=active_row,
            mission_todos=active_todos,
            recent_missions=tuple(_mission_row(job) for job in jobs[:50]),
            active_missions=tuple(_mission_row(job) for job in active_jobs[:20]),
            pending_approvals=tuple(
                _approval_row(job)
                for job in jobs
                if job.status == JobStatus.AWAITING_APPROVAL.value or job.requires_approval
            ),
            recent_events=tuple(_event_row(event) for event in metrics.get("recent_events", [])[-50:]),
            tests=tuple(_test_rows(jobs))[:30],
            files_risk={
                "files_touched": metrics.get("files_touched", {}),
                "risky_modules": metrics.get("risky_modules", {}),
                "active_files_modified": active_row.get("files_modified", []) if active_row else [],
                "active_risk": active_row.get("risk_summary", "") if active_row else "",
                "security_blocks": metrics.get("security_blocks", 0),
            },
            reports=tuple(
                _report_links(job)
                for job in jobs
                if isinstance(job.artifacts, dict) and job.artifacts.get("mission_report_path")
            ),
            run_tree=build_run_tree_from_jobs(jobs),
            code_graph=self.graph_snapshot,
            model_runtime=_model_runtime_card(jobs),
            warnings=warnings,
        )

    def observability_snapshot(self) -> JsonDict:
        """Aggregate Phase 3 runtime state for the advanced local dashboard.

        Reuses existing sources (workspace_locks, DiagnosticsService, web
        audit, mission artifacts). Local-only, fully redacted, never exposes
        secrets or raw payloads.
        """
        from nexo.diagnostics import DiagnosticsService
        from nexo.redaction import redact_sensitive_text

        data_dir = self.data_dir
        project_root = self.project_root

        locks: list[dict] = []
        lock_mgr = getattr(self.runtime, "workspace_locks", None)
        if lock_mgr is not None:
            try:
                locks = [lk.to_dict() for lk in lock_mgr.list_locks()]
            except Exception:
                locks = []

        conflicts: list[dict] = []
        for job in self.runtime.list_jobs():
            arts = job.artifacts if isinstance(job.artifacts, dict) else {}
            conflict = arts.get("mission_conflict")
            if isinstance(conflict, dict):
                conflicts.append({"job_id": job.job_id, **conflict})

        if project_root is None:
            diag = {"available": False, "reason": "project_root_not_configured"}
        else:
            try:
                diag = DiagnosticsService(project_root=project_root, runtime=self.runtime).build().to_dict()
            except Exception:
                diag = {}

        web_audit: list[dict] = []
        try:
            from nexo.web_tools import WebToolRunner

            web_audit = list(WebToolRunner(data_dir=data_dir).audit_log(limit=20))
        except Exception:
            web_audit = []

        model_decisions: list[dict] = []
        for job in self.runtime.list_jobs()[:20]:
            arts = job.artifacts if isinstance(job.artifacts, dict) else {}
            orch = arts.get("agent_orchestration")
            if isinstance(orch, dict):
                model_decisions.append(
                    {
                        "job_id": job.job_id,
                        "route_hint": orch.get("model_route_hint", ""),
                        "validation_floor": orch.get("validation_floor"),
                        "profiles": orch.get("profile_names", []),
                    }
                )

        return {
            "generated_at": _now(),
            "local_only": True,
            "workspace": str(project_root) if project_root is not None else "",
            "project_root": str(project_root) if project_root is not None else "",
            "data_dir": str(data_dir),
            "locks": locks,
            "conflicts": conflicts,
            "diagnostics": diag,
            "code_graph": self.graph_snapshot,
            "web_audit": [
                {k: redact_sensitive_text(str(v), 200) if isinstance(v, str) else v for k, v in entry.items()}
                for entry in web_audit
            ],
            "model_decisions": model_decisions,
        }

    def _active_job(self, jobs):
        active_id = str(self.runtime.active_job_id or "")
        if active_id:
            for job in jobs:
                if job.job_id == active_id:
                    return job
        for job in jobs:
            if job.status in {
                JobStatus.PLANNING.value,
                JobStatus.RUNNING.value,
                JobStatus.VALIDATING.value,
                JobStatus.REPAIRING.value,
                JobStatus.AWAITING_APPROVAL.value,
                JobStatus.BLOCKED.value,
            }:
                return job
        return jobs[0] if jobs else None


def render_dashboard_gate_html() -> str:
    """Token gate for browser-only dashboard bootstrap; it exposes no runtime data."""
    return """<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Nexo Dashboard</title>
  <style>
    :root { color-scheme: light; font-family: Segoe UI, Arial, sans-serif; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f4f6f8; color: #1f2933; }
    main { width: min(440px, calc(100vw - 32px)); background: #fff; border: 1px solid #d8dee7; border-radius: 8px; padding: 20px; }
    h1 { margin: 0 0 8px; font-size: 22px; }
    p { color: #5d6b7a; line-height: 1.45; }
    label { display: block; font-weight: 600; margin: 14px 0 6px; }
    input { width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px; font: inherit; }
    button { margin-top: 12px; border: 0; border-radius: 6px; padding: 10px 12px; background: #1d4ed8; color: #fff; font-weight: 600; cursor: pointer; }
    .status { min-height: 20px; margin-top: 12px; color: #b42318; }
  </style>
</head>
<body>
  <main>
    <h1>Nexo Dashboard</h1>
    <p>Dashboard token-gated. Pega el token local impreso por la CLI; se conserva solo en memoria de esta pagina.</p>
    <form id="tokenForm">
      <label for="tokenInput">Token local</label>
      <input id="tokenInput" type="password" autocomplete="off" spellcheck="false" autofocus>
      <button type="submit">Abrir dashboard</button>
    </form>
    <div id="status" class="status"></div>
  </main>
  <script>
    (function () {
      const form = document.getElementById("tokenForm");
      const input = document.getElementById("tokenInput");
      const status = document.getElementById("status");
      async function loadDashboard(token) {
        if (!token) { status.textContent = "Token requerido."; return; }
        status.textContent = "Verificando token local...";
        const res = await fetch("/dashboard", { headers: { "Authorization": "Bearer " + token } });
        if (!res.ok) {
          status.textContent = res.status === 401 ? "Token invalido o expirado." : "No se pudo cargar el dashboard.";
          return;
        }
        const html = await res.text();
        document.open();
        document.write(html);
        document.close();
        if (window.NexoDashboardAuth && typeof window.NexoDashboardAuth.setToken === "function") {
          window.NexoDashboardAuth.setToken(token);
          if (typeof window.NexoDashboardAuth.refresh === "function") {
            window.NexoDashboardAuth.refresh();
          }
        }
      }
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        const token = input.value.trim();
        input.value = "";
        loadDashboard(token).catch(function () { status.textContent = "Error cargando dashboard."; });
      });
    })();
  </script>
</body>
</html>"""


def render_dashboard_html(view: DashboardViewModel) -> str:
    data = view.to_dict()
    kpis = "\n".join(_render_kpi(card) for card in view.kpi_cards)
    active = _render_active_mission(view.active_mission)
    todos = _render_todo_timeline(view.mission_todos)
    missions = _render_mission_table(view.recent_missions)
    approvals = _render_approvals(view.pending_approvals)
    events = _render_events(view.recent_events)
    tests = _render_tests(view.tests)
    files = _render_files_risk(view.files_risk)
    reports = _render_reports(view.reports)
    run_tree = _render_run_tree(view.run_tree)
    code_graph = _render_code_graph(view.code_graph)
    model_runtime = _render_model_runtime(view.model_runtime)
    warnings = _render_warnings(view.warnings)
    return f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Nexo Dashboard</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f6f8;
      --panel: #ffffff;
      --line: #d8dee7;
      --text: #1f2933;
      --muted: #5d6b7a;
      --blue: #1d4ed8;
      --green: #147d64;
      --red: #b42318;
      --amber: #a15c07;
      --slate: #334155;
      font-family: Segoe UI, Arial, sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: var(--bg); color: var(--text); }}
    .topbar {{ background: #111827; color: #fff; padding: 18px 24px; }}
    .topbar-inner {{ max-width: 1320px; margin: 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }}
    h1 {{ margin: 0; font-size: 24px; }}
    h2 {{ margin: 0 0 12px; font-size: 17px; }}
    h3 {{ margin: 0 0 6px; font-size: 15px; }}
    main {{ max-width: 1320px; margin: 0 auto; padding: 18px; display: grid; gap: 16px; }}
    .links a, .btn {{ color: #fff; border: 1px solid rgba(255,255,255,.35); border-radius: 6px; padding: 7px 10px; text-decoration: none; margin-left: 6px; background: transparent; cursor: pointer; }}
    .badge {{ display: inline-flex; align-items: center; gap: 6px; border-radius: 999px; padding: 4px 9px; font-size: 12px; font-weight: 600; background: #e2e8f0; color: var(--slate); }}
    .badge.healthy {{ background: #dff7ed; color: var(--green); }}
    .badge.running {{ background: #dbeafe; color: var(--blue); }}
    .badge.blocked, .badge.failed {{ background: #fee2e2; color: var(--red); }}
    .badge.degraded, .badge.awaiting_approval {{ background: #fff2cc; color: var(--amber); }}
    .grid {{ display: grid; gap: 14px; }}
    .kpis {{ grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }}
    .twocol {{ grid-template-columns: minmax(0, 1.2fr) minmax(320px, .8fr); }}
    .threecol {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
    .panel {{ background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 16px; min-width: 0; }}
    .kpi {{ border-left: 4px solid var(--blue); min-height: 94px; }}
    .kpi.warn {{ border-left-color: var(--amber); }}
    .kpi.bad {{ border-left-color: var(--red); }}
    .kpi.good {{ border-left-color: var(--green); }}
    .kpi strong {{ display: block; font-size: 25px; line-height: 1.2; margin-top: 6px; }}
    .meta {{ color: var(--muted); font-size: 13px; }}
    .objective {{ font-size: 18px; margin: 6px 0 10px; overflow-wrap: anywhere; }}
    .progressbar {{ width: 100%; height: 10px; border-radius: 999px; background: #e5e7eb; overflow: hidden; margin: 10px 0; }}
    .progressbar > span {{ display: block; height: 100%; background: var(--blue); }}
    .timeline {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }}
    .todo {{ border-left: 4px solid #cbd5e1; background: #f8fafc; border-radius: 6px; padding: 10px 12px; }}
    .todo.done {{ border-left-color: var(--green); }}
    .todo.running {{ border-left-color: var(--blue); }}
    .todo.blocked, .todo.failed {{ border-left-color: var(--red); }}
    .todo.skipped {{ border-left-color: #64748b; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; border-bottom: 1px solid #e6ebf1; padding: 9px 8px; vertical-align: top; }}
    th {{ color: #3b4754; background: #f8fafc; position: sticky; top: 0; }}
    td {{ overflow-wrap: anywhere; }}
    .filters {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }}
    .filters input, .filters select {{ border: 1px solid var(--line); border-radius: 6px; padding: 8px; min-width: 150px; }}
    ul.clean {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }}
    li.row {{ border: 1px solid #e6ebf1; border-radius: 6px; padding: 9px; background: #fbfdff; }}
    code {{ background: #edf2f7; border-radius: 4px; padding: 2px 4px; }}
    a {{ color: #1457a8; }}
    .empty {{ color: var(--muted); background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 14px; }}
    .warnbox {{ border-color: #f2c94c; background: #fffbeb; }}
    @media (max-width: 900px) {{ .twocol, .threecol {{ grid-template-columns: 1fr; }} .links a, .btn {{ margin: 4px 4px 0 0; }} }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div>
        <h1>Nexo Dashboard</h1>
        <div class="meta">{_e(data["project"].get("name"))} | data_dir={_e(data["project"].get("data_dir"))}</div>
      </div>
      <div>
        <span id="health" class="badge {_e(view.runtime_health)}">{_e(view.runtime_health)}</span>
        <span class="meta">Ultima actualizacion: <span id="last-refresh">{_e(view.generated_at)}</span></span>
        <span class="links"><a href="#" data-api-link="/status">/status</a><a href="#" data-api-link="/metrics">/metrics</a><a href="#" data-api-link="/dashboard/data">data</a><a href="#" data-api-link="/dashboard/run-tree">run tree</a></span>
        <button class="btn" onclick="window.location.reload()">Refresh</button>
      </div>
    </div>
  </header>
  <main>
    {warnings}
    <section class="grid kpis">{kpis}</section>
    <section class="grid twocol">
      <div class="panel">{active}</div>
      <div class="panel"><h2>MissionTodo timeline</h2>{todos}</div>
    </section>
    <section class="panel"><h2>Run tree</h2>{run_tree}</section>
    <section class="panel"><h2>Misiones recientes</h2>{_filters_html()}{missions}</section>
    <section class="grid threecol">
      <div class="panel"><h2>Aprobaciones pendientes</h2>{approvals}</div>
      <div class="panel"><h2>Eventos recientes</h2>{events}</div>
      <div class="panel"><h2>Tests recientes</h2>{tests}</div>
    </section>
    <section class="panel"><h2>Model Runtime</h2>{model_runtime}</section>
    <section class="grid twocol">
      <div class="panel"><h2>Files / Risk</h2>{files}</div>
      <div class="panel"><h2>Reportes</h2>{reports}</div>
    </section>
    <section class="panel"><h2>Graph Layer</h2>{code_graph}</section>
  </main>
  <script>
    (function () {{
    let bearerToken = '';
    function setDashboardToken(value) {{
      bearerToken = String(value || '').trim();
    }}
    function dashboardToken() {{
      if (bearerToken) return bearerToken;
      try {{ bearerToken = (window.prompt('Token de la API local impreso por la CLI:') || '').trim(); }} catch (e) {{ bearerToken = ''; }}
      return bearerToken;
    }}
    async function apiGetJson(path) {{
      const token = dashboardToken();
      if (!token) return null;
      const res = await fetch(path, {{ headers: {{ 'Authorization': 'Bearer ' + token }} }});
      const text = await res.text();
      let data = null;
      try {{ data = text ? JSON.parse(text) : null; }} catch (e) {{ data = {{ _raw: text }}; }}
      if (res.status === 401) {{
        bearerToken = '';
        return null;
      }}
      return res.ok ? data : null;
    }}
    function openApiPayload(path, data) {{
      const win = window.open('', '_blank', 'noopener,noreferrer');
      if (!win) {{
        window.alert(JSON.stringify(data, null, 2));
        return;
      }}
      win.document.open();
      win.document.write('<!doctype html><title>Nexo API</title><body><pre></pre></body>');
      win.document.close();
      win.document.title = 'Nexo ' + path;
      win.document.querySelector('pre').textContent = JSON.stringify(data, null, 2);
    }}
    const rows = () => Array.from(document.querySelectorAll('[data-mission-row]'));
    function applyFilters() {{
      const status = document.getElementById('statusFilter').value;
      const mode = document.getElementById('modeFilter').value;
      const text = document.getElementById('textFilter').value.toLowerCase();
      rows().forEach(row => {{
        const okStatus = !status || row.dataset.status === status;
        const okMode = !mode || row.dataset.mode === mode;
        const okText = !text || row.textContent.toLowerCase().includes(text);
        row.style.display = okStatus && okMode && okText ? '' : 'none';
      }});
    }}
    document.querySelectorAll('.filters input,.filters select').forEach(el => el.addEventListener('input', applyFilters));
    document.querySelectorAll('[data-api-link]').forEach(el => el.addEventListener('click', event => {{
      event.preventDefault();
      apiGetJson(el.dataset.apiLink).then(data => {{ if (data) openApiPayload(el.dataset.apiLink, data); }}).catch(() => {{}});
    }}));
    function refreshDashboardData() {{
      return apiGetJson('/dashboard/data').then(data => {{
        if (!data) return;
        document.getElementById('last-refresh').textContent = data.generated_at;
        const health = document.getElementById('health');
        health.textContent = data.runtime_health;
        health.className = 'badge ' + data.runtime_health;
      }}).catch(() => {{}});
    }}
    window.NexoDashboardAuth = {{
      setToken: setDashboardToken,
      refresh: refreshDashboardData
    }};
    setInterval(refreshDashboardData, 10000);
    }})();
  </script>
</body>
</html>"""


def _mission_row(job) -> JsonDict:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    mode = str(artifacts.get("mission_mode", "") or "")
    mode_sequence = list(
        artifacts.get("mission_mode_sequence", []) if isinstance(artifacts.get("mission_mode_sequence"), list) else []
    )
    workflow_phases = list(
        (artifacts.get("mission_mode_profile") or {}).get("workflow_phases", [])
        if isinstance(artifacts.get("mission_mode_profile"), dict)
        else []
    )
    if not mode:
        raw_actions = artifacts.get("expected_actions")
        expected_actions = (
            tuple(str(item) for item in raw_actions if isinstance(item, str)) if isinstance(raw_actions, list) else ()
        )
        profile = mode_profile_for_objective(
            job.objective,
            mode_hint=job.kind,
            autonomous=bool(getattr(job, "autonomous", False)),
            expected_actions=expected_actions,
        )
        mode = profile.mode.value
        mode_sequence = [item.value for item in profile.sequence]
        workflow_phases = list(profile.workflow_phases)
    todos = todos_from_artifacts(artifacts)
    progress = progress_for_todos(todos)
    memory = memory_from_job(job)
    tests = [
        {
            "action_id": item.action_id,
            "summary": redact_sensitive_text(item.summary, 240),
            "status": item.status,
            "paths": list(item.paths),
            "created_at": item.created_at,
        }
        for item in memory.observations
        if item.action_type == "run_tests"
    ]
    report_path = str(artifacts.get("mission_report_path", ""))
    pending = artifacts.get("pending_action") if isinstance(artifacts.get("pending_action"), dict) else {}
    snapshots_enabled = patch_snapshots_enabled()
    return {
        "job_id": job.job_id,
        "short_id": job.job_id[:12],
        "objective": redact_sensitive_text(job.objective, 500),
        "status": job.status,
        "phase": str((job.task_state or {}).get("current_step", "")) if isinstance(job.task_state, dict) else "",
        "mode": mode,
        "mode_sequence": mode_sequence,
        "workflow_phases": workflow_phases,
        "progress": progress,
        "todos": tuple(_todo_row(todo) for todo in todos),
        "current_todo": progress.get("current", ""),
        "next_action": _next_action(artifacts),
        "recommended_next_action": _recommended_next_action(artifacts),
        "risk_summary": _risk_summary(artifacts),
        "pending_action": {
            "risk_class": redact_sensitive_text(pending.get("risk_class", ""), 120)
            if isinstance(pending, dict)
            else "",
            "reason": redact_sensitive_text(pending.get("no_auto_approval_reason", ""), 240)
            if isinstance(pending, dict)
            else "",
            "action_type": redact_sensitive_text(pending.get("action_type", pending.get("description", "")), 180)
            if isinstance(pending, dict)
            else "",
        },
        "worktree": _worktree_row(artifacts),
        "worktree_cleanup": _worktree_cleanup_row(artifacts),
        "checkpoints": {
            "count": len(memory.semantic_checkpoints),
            "href": f"/missions/{job.job_id}/checkpoints",
            "restore_supported": snapshots_enabled,
            "restore_mechanism": "restore_patch" if snapshots_enabled else "",
        },
        "approvals_pending": bool(job.status == JobStatus.AWAITING_APPROVAL.value or job.requires_approval),
        "files_modified": list(modified_paths_from_memory(memory)),
        "tests": tests,
        "model": redact_sensitive_text(artifacts.get("model_alias", ""), 120),
        "model_provider": redact_sensitive_text(artifacts.get("model_provider", ""), 120),
        "model_selection_mode": redact_sensitive_text(artifacts.get("model_selection_mode", ""), 120),
        "fallback_used": bool(artifacts.get("fallback_used", False)),
        "tokens": (artifacts.get("llm_usage") or {}).get("estimated_tokens", 0)
        if isinstance(artifacts.get("llm_usage"), dict)
        else 0,
        "llm_usage": artifacts.get("llm_usage", {}) if isinstance(artifacts.get("llm_usage"), dict) else {},
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "report_path": report_path,
        "report_links": _report_links(job) if report_path else {},
        "blocked_reason": redact_sensitive_text(job.blocked_reason, 300),
    }


def _worktree_row(artifacts: JsonDict) -> JsonDict:
    raw = _json_dict(artifacts.get("worktree"))
    if not raw:
        return {}
    name = str(raw.get("name", raw.get("slug", "")) or "").strip()
    path = str(raw.get("path", raw.get("isolated_root", "")) or "").strip()
    if not name and not path:
        return {}
    return {
        "name": redact_sensitive_text(name, 160),
        "path": redact_sensitive_text(path, 600),
        "managed": bool(name),
    }


def _worktree_cleanup_row(artifacts: JsonDict) -> JsonDict:
    raw = _json_dict(artifacts.get("worktree_cleanup"))
    if not raw:
        return {}
    return {
        "status": redact_sensitive_text(raw.get("status", ""), 80),
        "action": redact_sensitive_text(raw.get("action", ""), 80),
        "name": redact_sensitive_text(raw.get("name", ""), 160),
        "path": redact_sensitive_text(raw.get("path", ""), 600),
        "terminal_status": redact_sensitive_text(raw.get("terminal_status", ""), 80),
        "risk_class": redact_sensitive_text(raw.get("risk_class", ""), 120),
        "confirmation_policy": redact_sensitive_text(raw.get("confirmation_policy", ""), 80),
        "confirmation_token": redact_sensitive_text(raw.get("confirmation_token", ""), 80),
        "requires_confirmation": bool(raw.get("requires_confirmation", False)),
        "cleanup_available": bool(raw.get("cleanup_available", raw.get("status") == "pending_confirmation")),
        "reason": redact_sensitive_text(raw.get("reason", ""), 240),
    }


def _todo_row(todo) -> JsonDict:
    return {
        "id": todo.id,
        "title": redact_sensitive_text(todo.title, 220),
        "status": todo.status,
        "evidence": redact_sensitive_text(todo.evidence or "", 260),
        "risk": redact_sensitive_text(todo.risk or "", 160),
        "related_action_id": todo.related_action_id or "",
        "related_checkpoint_id": todo.related_checkpoint_id or "",
    }


def _approval_row(job) -> JsonDict:
    row = _mission_row(job)
    pending = _json_dict(row.get("pending_action"))
    return {
        "job_id": row["job_id"],
        "short_id": row["short_id"],
        "objective": row["objective"],
        "status": row["status"],
        "risk_class": pending.get("risk_class", "") or row.get("risk_summary", ""),
        "reason": pending.get("reason", "") or row.get("blocked_reason", ""),
        "action": pending.get("action_type", "") or row.get("next_action", ""),
        "files": row.get("files_modified", []),
    }


def _event_row(event: JsonDict) -> JsonDict:
    payload = _json_dict(event.get("payload"))
    return {
        "event_type": redact_sensitive_text(event.get("event_type", ""), 160),
        "job_id": redact_sensitive_text(event.get("job_id") or event.get("mission_id") or "", 120),
        "timestamp": redact_sensitive_text(event.get("timestamp") or event.get("created_at") or "", 80),
        "reason": redact_sensitive_text(event.get("reason") or payload.get("reason", ""), 240),
        "status": redact_sensitive_text(event.get("status") or payload.get("status", ""), 80),
        "severity": redact_sensitive_text(event.get("severity", "info"), 40),
    }


def _test_rows(jobs) -> list[JsonDict]:
    rows: list[JsonDict] = []
    for job in jobs:
        row = _mission_row(job)
        for item in row["tests"]:
            rows.append(
                {
                    "job_id": row["job_id"],
                    "short_id": row["short_id"],
                    "command": item["summary"],
                    "status": item["status"],
                    "created_at": item["created_at"],
                    "paths": item["paths"],
                }
            )
    return rows


def _report_links(job) -> dict[str, str]:
    report_path = Path(str(job.artifacts.get("mission_report_path", "")))
    base = report_path.parent if report_path.name else Path()
    return {
        "job_id": job.job_id,
        "short_id": job.job_id[:12],
        "status": job.status,
        "updated_at": job.updated_at,
        "report_md": f"/reports/{job.job_id}/report.md",
        "report_json": f"/reports/{job.job_id}/report.json",
        "safe_diff": f"/reports/{job.job_id}/safe_diff.patch",
        "timeline": f"/reports/{job.job_id}/timeline.jsonl",
        "local_path": str(base),
    }


def _kpi_cards(metrics: JsonDict) -> tuple[JsonDict, ...]:
    return (
        _kpi("Misiones totales", metrics.get("missions_total", 0), "neutral", "Jobs persistidos en el runtime local."),
        _kpi("Completadas", metrics.get("missions_completed", 0), "good", "Misiones cerradas como completed."),
        _kpi("Fallidas", metrics.get("missions_failed", 0), "bad", "Misiones cerradas como failed."),
        _kpi(
            "Bloqueadas",
            metrics.get("missions_blocked", 0),
            "warn",
            "Misiones que requieren intervencion o nueva estrategia.",
        ),
        _kpi("Canceladas", metrics.get("missions_cancelled", 0), "neutral", "Misiones canceladas por operador."),
        _kpi(
            "Success rate",
            f"{float(metrics.get('success_rate', 0.0) or 0.0):.0%}",
            "good",
            "Completadas sobre terminales.",
        ),
        _kpi("Rollbacks", metrics.get("rollback_count", 0), "warn", "Rollbacks registrados en trazas."),
        _kpi("Tests ejecutados", metrics.get("tests_executed", 0), "neutral", "Acciones run_tests completadas."),
        _kpi(
            "Patches aplicados",
            metrics.get("patches_applied", 0),
            "neutral",
            "Patches aplicados segun eventos/artifacts.",
        ),
        _kpi(
            "Bloqueos seguridad",
            metrics.get("security_blocks", 0),
            "warn",
            "Acciones bloqueadas o pendientes por seguridad.",
        ),
        _kpi("Aprobaciones", metrics.get("pending_approvals", 0), "warn", "Aprobaciones pendientes."),
        _kpi(
            "Duracion promedio",
            f"{float(metrics.get('average_duration_seconds', 0.0) or 0.0):.1f}s",
            "neutral",
            "Duracion media de terminales.",
        ),
        _kpi("Tokens estimados", metrics.get("estimated_tokens", 0), "neutral", "Uso estimado si existe medicion."),
    )


def _kpi(label: str, value: object, tone: str, help_text: str) -> JsonDict:
    return {"label": label, "value": value, "tone": tone, "help": help_text}


def _runtime_health(active_jobs, metrics: JsonDict, status: JsonDict) -> str:
    if int(status.get("pending_approvals_count", 0) or 0) > 0:
        return "blocked"
    if any(job.status == JobStatus.BLOCKED.value for job in active_jobs):
        return "blocked"
    if int(metrics.get("missions_failed", 0) or 0) and not active_jobs:
        return "degraded"
    if any(
        job.status
        in {JobStatus.RUNNING.value, JobStatus.PLANNING.value, JobStatus.VALIDATING.value, JobStatus.REPAIRING.value}
        for job in active_jobs
    ):
        return "running"
    if not active_jobs:
        return "idle"
    return "healthy"


def _warnings_for(jobs, metrics: JsonDict, status: JsonDict) -> list[str]:
    warnings: list[str] = []
    if int(status.get("pending_approvals_count", 0) or 0) > 0:
        warnings.append("Hay aprobaciones pendientes. El dashboard es read-only; usa CLI/API para aprobar o cancelar.")
    if int(metrics.get("security_blocks", 0) or 0) > 0:
        warnings.append("Se registraron acciones bloqueadas por seguridad.")
    if any(job.status == JobStatus.BLOCKED.value for job in jobs):
        warnings.append("Hay misiones bloqueadas que requieren revision.")
    return warnings[:5]


def _next_action(artifacts: JsonDict) -> str:
    actions = artifacts.get("actions")
    if isinstance(actions, list):
        for action in actions:
            if isinstance(action, dict) and str(action.get("status", "")) in {
                "pending",
                "running",
                "awaiting_approval",
            }:
                return redact_sensitive_text(action.get("action_type", ""), 160)
    return ""


def _recommended_next_action(artifacts: JsonDict) -> str:
    for key in ("mission_verification", "completion_evaluation", "last_decision"):
        payload = artifacts.get(key)
        if isinstance(payload, dict):
            value = (
                payload.get("recommended_next_action")
                or payload.get("next_recommended_action")
                or payload.get("rationale")
            )
            if value:
                return redact_sensitive_text(value, 240)
    return ""


def _risk_summary(artifacts: JsonDict) -> str:
    pending = artifacts.get("pending_action")
    if isinstance(pending, dict):
        risk = str(pending.get("risk_class", "") or "approval_required")
        reason = str(pending.get("no_auto_approval_reason", "") or "")
        return redact_sensitive_text(f"{risk}: {reason}".strip(": "), 260)
    risks = artifacts.get("risks")
    if isinstance(risks, list) and risks:
        return redact_sensitive_text(", ".join(str(item) for item in risks[:3]), 260)
    return "sin riesgos registrados"


def _render_kpi(card: JsonDict) -> str:
    return (
        f'<article class="panel kpi {_e(card.get("tone"))}" title="{_e(card.get("help"))}">'
        f'<span class="meta">{_e(card.get("label"))}</span>'
        f"<strong>{_e(card.get('value'))}</strong>"
        "</article>"
    )


def _render_active_mission(item: JsonDict) -> str:
    if not item:
        return '<h2>Mision activa</h2><div class="empty">Sin mision activa. Cuando crees una mision, aparecera aqui con progreso y riesgos.</div>'
    progress = _json_dict(item.get("progress"))
    percent = int(progress.get("percent", 0) or 0)
    links = _json_dict(item.get("report_links"))
    report_links = _inline_report_links(links) if links else '<span class="meta">Sin reporte final aun.</span>'
    checkpoints = _json_dict(item.get("checkpoints"))
    return (
        "<h2>Mision activa</h2>"
        f'<span class="badge {_e(item.get("status"))}">{_e(item.get("status"))}</span> '
        f'<span class="badge">{_e(item.get("mode") or "mode n/a")}</span>'
        f'<p class="objective">{_e(item.get("objective"))}</p>'
        f'<div class="meta">job={_e(item.get("short_id"))} | fase={_e(item.get("phase") or item.get("status"))} | updated={_e(item.get("updated_at"))}</div>'
        f'<div class="progressbar"><span style="width:{max(0, min(100, percent))}%"></span></div>'
        f'<div class="meta">Progreso {percent}% | current={_e(item.get("current_todo") or "n/a")} | next={_e(item.get("next_action") or "evaluar")}</div>'
        f"<p><strong>Secuencia:</strong> {_e(' -> '.join(item.get('mode_sequence', []) or []) or 'n/a')}</p>"
        f"<p><strong>Fases:</strong> {_e(' -> '.join(item.get('workflow_phases', []) or []) or 'n/a')}</p>"
        f"<p><strong>Riesgo:</strong> {_e(item.get('risk_summary'))}</p>"
        f"<p><strong>Worktree:</strong> {_e(_worktree_status_text(item))}</p>"
        f"<p><strong>Checkpoints:</strong> {_e(checkpoints.get('count', 0))} | restore={_e('restore_patch' if checkpoints.get('restore_supported') else 'preview-only')}</p>"
        f"<p><strong>Modelo:</strong> {_e(item.get('model') or 'n/a')} | {_e(item.get('model_provider') or 'n/a')} | modo={_e(item.get('model_selection_mode') or 'n/a')} | fallback={_e(item.get('fallback_used'))}</p>"
        f"<p><strong>Recomendacion:</strong> {_e(item.get('recommended_next_action') or 'sin recomendacion registrada')}</p>"
        f"<p><strong>Reportes:</strong> {report_links}</p>"
    )


def _render_todo_timeline(todos) -> str:
    if not todos:
        return '<div class="empty">Sin MissionTodo persistido para la mision activa.</div>'
    rows = []
    for todo in todos:
        rows.append(
            '<li class="todo {status}">'
            "<h3>{title}</h3>"
            '<div class="meta">estado={status} | action={action} | checkpoint={checkpoint}</div>'
            "<div>{evidence}</div>"
            '<div class="meta">riesgo={risk}</div>'
            "</li>".format(
                status=_e(todo.get("status")),
                title=_e(todo.get("title")),
                action=_e(todo.get("related_action_id") or "n/a"),
                checkpoint=_e(todo.get("related_checkpoint_id") or "n/a"),
                evidence=_e(todo.get("evidence") or "sin evidencia registrada"),
                risk=_e(todo.get("risk") or "sin riesgo"),
            )
        )
    return '<ul class="timeline">' + "\n".join(rows) + "</ul>"


def _filters_html() -> str:
    return (
        '<div class="filters">'
        '<input id="textFilter" placeholder="Buscar objetivo, archivo, job...">'
        '<select id="statusFilter"><option value="">Todos los estados</option>'
        + "".join(f'<option value="{status.value}">{status.value}</option>' for status in JobStatus)
        + "</select>"
        '<select id="modeFilter"><option value="">Todos los modos</option>'
        + "".join(
            f'<option value="{mode}">{mode}</option>'
            for mode in ("EXPLORE", "PLAN", "BUILD", "REVIEW", "DEBUG", "AUTONOMOUS")
        )
        + "</select></div>"
    )


def _render_mission_table(missions) -> str:
    if not missions:
        return '<div class="empty">Sin misiones registradas todavia.</div>'
    rows = []
    for item in missions:
        progress = _json_dict(item.get("progress"))
        links = _json_dict(item.get("report_links"))
        rows.append(
            '<tr data-mission-row data-status="{status}" data-mode="{mode}">'
            '<td><code>{short}</code><br><span class="meta">{updated}</span></td>'
            "<td>{objective}</td>"
            '<td><span class="badge {status}">{status}</span></td>'
            "<td>{mode}</td>"
            "<td>{progress}%</td>"
            "<td>{worktree}</td>"
            "<td>{files}</td>"
            "<td>{risk}</td>"
            "<td>{report}</td>"
            "</tr>".format(
                short=_e(item.get("short_id")),
                updated=_e(item.get("updated_at")),
                objective=_e(item.get("objective")),
                status=_e(item.get("status")),
                mode=_e(item.get("mode")),
                progress=_e(progress.get("percent", 0)),
                worktree=_e(_worktree_status_text(item)),
                files=_e(", ".join(item.get("files_modified", []) or []) or "sin datos"),
                risk=_e(item.get("risk_summary")),
                report=_inline_report_links(links) if links else "n/a",
            )
        )
    return (
        '<div style="overflow:auto"><table><thead><tr><th>Job</th><th>Objetivo</th><th>Estado</th><th>Modo</th><th>Progreso</th><th>Worktree</th><th>Archivos</th><th>Riesgo</th><th>Reporte</th></tr></thead><tbody>'
        + "\n".join(rows)
        + "</tbody></table></div>"
    )


def _worktree_status_text(item: JsonDict) -> str:
    worktree = _json_dict(item.get("worktree"))
    cleanup = _json_dict(item.get("worktree_cleanup"))
    name = str(worktree.get("name", "") or cleanup.get("name", "") or "").strip()
    if not name:
        return "checkout principal"
    status = str(cleanup.get("status", "") or "").strip()
    if status == "pending_confirmation":
        return f"{name} | cleanup pendiente confirm_strict"
    if status == "blocked":
        reason = str(cleanup.get("reason", "") or "blocked").strip()
        return f"{name} | cleanup bloqueado: {reason}"
    return name


def _render_approvals(approvals) -> str:
    if not approvals:
        return '<div class="empty">Sin aprobaciones pendientes.</div>'
    rows = []
    for item in approvals:
        rows.append(
            f'<li class="row"><strong>{_e(item.get("short_id"))}</strong> {_e(item.get("objective"))}<br>'
            f'<span class="meta">risk={_e(item.get("risk_class"))} | action={_e(item.get("action"))}</span><br>'
            f"{_e(item.get('reason') or 'Usa /approve, /cancel o los endpoints de approvals.')}</li>"
        )
    return '<ul class="clean">' + "\n".join(rows) + "</ul>"


def _render_events(events) -> str:
    if not events:
        return '<div class="empty">Sin eventos recientes.</div>'
    rows = [
        f'<li class="row"><code>{_e(item.get("event_type"))}</code> <span class="badge">{_e(item.get("severity"))}</span><br>'
        f'<span class="meta">{_e(item.get("timestamp"))} | job={_e(item.get("job_id"))} | status={_e(item.get("status"))}</span><br>'
        f"{_e(item.get('reason'))}</li>"
        for item in events
    ]
    return '<ul class="clean">' + "\n".join(rows) + "</ul>"


def _render_tests(tests) -> str:
    if not tests:
        return '<div class="empty">Sin tests registrados en observations/artifacts.</div>'
    rows = [
        f'<li class="row"><strong>{_e(item.get("status"))}</strong> {_e(item.get("command"))}<br>'
        f'<span class="meta">job={_e(item.get("short_id"))} | {_e(item.get("created_at"))}</span></li>'
        for item in tests
    ]
    return '<ul class="clean">' + "\n".join(rows) + "</ul>"


def _render_files_risk(files_risk: JsonDict) -> str:
    files = dict(files_risk.get("files_touched", {}) or {})
    risky = dict(files_risk.get("risky_modules", {}) or {})
    active = files_risk.get("active_files_modified", []) or []
    file_rows = (
        "".join(f'<li>{_e(path)} <span class="meta">{_e(count)}</span></li>' for path, count in files.items())
        or "<li>Sin archivos tocados registrados.</li>"
    )
    risk_rows = (
        "".join(f'<li>{_e(path)} <span class="meta">{_e(count)}</span></li>' for path, count in risky.items())
        or "<li>Sin modulos riesgosos registrados.</li>"
    )
    active_rows = "".join(f"<li>{_e(path)}</li>" for path in active) or "<li>Sin cambios en la mision activa.</li>"
    return (
        '<div class="grid threecol">'
        f"<div><h3>Mas tocados</h3><ul>{file_rows}</ul></div>"
        f"<div><h3>Riesgo historico</h3><ul>{risk_rows}</ul></div>"
        f'<div><h3>Mision activa</h3><ul>{active_rows}</ul><p class="meta">security_blocks={_e(files_risk.get("security_blocks", 0))}</p></div>'
        "</div>"
    )


def _render_reports(reports) -> str:
    if not reports:
        return '<div class="empty">Sin reportes finales disponibles.</div>'
    rows = [
        '<li class="row"><strong>{short}</strong> <span class="badge {status}">{status}</span><br>{links}<br><span class="meta">updated={updated}</span></li>'.format(
            short=_e(item.get("short_id")),
            status=_e(item.get("status")),
            links=_inline_report_links(item),
            updated=_e(item.get("updated_at")),
        )
        for item in reports
    ]
    return '<ul class="clean">' + "\n".join(rows) + "</ul>"


def _render_run_tree(item: JsonDict) -> str:
    jobs_raw = item.get("jobs")
    jobs = jobs_raw if isinstance(jobs_raw, list) else []
    if not jobs:
        return '<div class="empty">Sin runs registrados.</div>'
    summary_raw = item.get("summary")
    summary = summary_raw if isinstance(summary_raw, dict) else {}
    header = (
        f'<p class="meta">status={_e(summary.get("runtime_status"))} | '
        f"jobs={_e(summary.get('total_jobs', 0))} | active={_e(summary.get('active_jobs', 0))}</p>"
    )
    rows = []
    for mission in jobs[:10]:
        if not isinstance(mission, dict):
            continue
        groups = []
        for group in mission.get("children", []) or []:
            if not isinstance(group, dict):
                continue
            children_raw = group.get("children")
            children = children_raw if isinstance(children_raw, list) else []
            groups.append(
                '<li><strong>{label}</strong>: {status} <span class="meta">{count} nodo(s)</span></li>'.format(
                    label=_e(group.get("label")),
                    status=_e(group.get("status")),
                    count=_e(len(children)),
                )
            )
        progress_raw = mission.get("progress")
        progress = progress_raw if isinstance(progress_raw, dict) else {}
        rows.append(
            '<li class="row"><strong>{short}</strong> <span class="badge {status}">{status}</span> '
            '<span class="badge">{mode}</span><br><span>{objective}</span><br>'
            '<span class="meta">progreso={progress}% | updated={updated}</span>'
            "<ul>{groups}</ul></li>".format(
                short=_e(mission.get("label")),
                status=_e(mission.get("status")),
                mode=_e(mission.get("mode")),
                objective=_e(mission.get("objective")),
                progress=_e(progress.get("percent", 0)),
                updated=_e(mission.get("updated_at")),
                groups="".join(groups),
            )
        )
    return header + '<ul class="clean">' + "\n".join(rows) + "</ul>"


def _render_code_graph(item: JsonDict) -> str:
    if not item:
        return '<div class="empty">Graph layer sin snapshot disponible.</div>'
    available = bool(item.get("available", False))
    ready = bool(item.get("ready", False))
    status = "ready" if ready else "fallback"
    if not available:
        status = "disabled"
    rows = [
        ("Estado", status),
        ("Backend", item.get("backend", "")),
        ("Nodos", item.get("node_count", 0)),
        ("Aristas", item.get("edge_count", 0)),
        ("Truncado", item.get("truncated", False)),
        ("Comunidades", item.get("communities_available", False)),
        ("Contrato", item.get("graph_contract_version", "")),
    ]
    rendered = "".join(f'<li class="row"><strong>{_e(label)}:</strong> {_e(value)}</li>' for label, value in rows)
    return '<ul class="clean">' + rendered + "</ul>"


def _model_runtime_card(jobs) -> JsonDict:
    for job in jobs:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        model_alias = str(artifacts.get("model_alias", "") or "")
        if not model_alias:
            continue
        usage = _json_dict(artifacts.get("llm_usage"))
        return {
            "active_backend": model_alias,
            "provider": str(artifacts.get("model_provider", "") or ""),
            "mode": str(artifacts.get("model_selection_mode", "") or ""),
            "context": usage.get("prompt_tokens", 0),
            "last_benchmark": usage.get("tokens_per_second", 0),
            "fallback_used": bool(artifacts.get("fallback_used", False)),
            "tokens_per_second": usage.get("tokens_per_second", 0),
            "latency_ms": usage.get("latency_ms", 0),
        }
    return {}


def _render_model_runtime(item: JsonDict) -> str:
    if not item:
        return '<div class="empty">Sin datos recientes de runtime de modelo.</div>'
    return (
        '<ul class="clean">'
        f'<li class="row"><strong>Active backend:</strong> {_e(item.get("active_backend"))}</li>'
        f'<li class="row"><strong>Provider:</strong> {_e(item.get("provider"))}</li>'
        f'<li class="row"><strong>Mode:</strong> {_e(item.get("mode") or "n/a")}</li>'
        f'<li class="row"><strong>Prompt tokens:</strong> {_e(item.get("context", 0))}</li>'
        f'<li class="row"><strong>Last benchmark:</strong> {_e(item.get("last_benchmark", 0))} tok/s</li>'
        f'<li class="row"><strong>Fallback:</strong> {_e(item.get("fallback_used"))}</li>'
        f'<li class="row"><strong>Latency:</strong> {_e(item.get("latency_ms", 0))} ms</li>'
        "</ul>"
    )


def _render_warnings(warnings) -> str:
    if not warnings:
        return ""
    rows = "".join(f"<li>{_e(item)}</li>" for item in warnings)
    return f'<section class="panel warnbox"><h2>Atencion operativa</h2><ul>{rows}</ul></section>'


def _inline_report_links(links: JsonDict) -> str:
    if not links:
        return ""
    return (
        f'<a href="{_e(links.get("report_md"))}">report.md</a> '
        f'<a href="{_e(links.get("report_json"))}">report.json</a> '
        f'<a href="{_e(links.get("safe_diff"))}">safe_diff.patch</a> '
        f'<a href="{_e(links.get("timeline"))}">timeline.jsonl</a>'
    )


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _e(value: object) -> str:
    return html.escape(str(value or ""), quote=True)
