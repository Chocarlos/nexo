"""Console web: cara grafica unificada de Nexo (observa + actua) (GAP-NEXO-003).

Nombre neutro propio de Nexo ("Console") — sin terminos de productos de terceros.
Es una pagina REAL conectada al backend ya operativo (no un mock). Fusiona en una
sola cara las dos superficies web previas:
- Observabilidad (antes /dashboard, read-only): salud del runtime, KPIs, mision
  activa y eventos recientes, poblada desde `GET /dashboard/data`.
- Accion (operacional): crea misiones con `POST /missions` (contexto + modelo +
  effort que el modelo USA), pobla pickers desde `GET /context/capabilities`,
  muestra el diff redactado de `GET /missions/<id>/diff`; lista approvals desde
  `GET /dashboard/data` (view model) y actua con `POST /approvals/<id>/approve|reject`.

Modelo de seguridad (browser-auth gap) — bootstrap sin bearer embebido (NEXO-AUDIT-008):
- SOLO el GET bootstrap de `/console` se sirve con exencion de auth y SOLO desde
  loopback (el server ya esta pineado a loopback). El bearer NO se inyecta en el
  HTML; la pagina lo mantiene solo en memoria tras pedir al usuario el token que
  la CLI imprime al arrancar.
- TODOS los endpoints de datos y POST siguen token-gated (sin cambios).
- Same-Origin Policy impide que otra web lea el token desde `/console`
  (sin CORS permisivo); los POST mutantes exigen el header Bearer -> CSRF mitigado.
- Render por DOM con textContent (nunca innerHTML para datos del API) -> sin XSS.
- security-first: las acciones sensibles piden el token `confirm_strict` en un
  modal y lo envian a `POST /approvals/<id>/approve` (mismo gate del runtime; la
  GUI no lo esquiva).
"""

from __future__ import annotations


def render_console_html(auth_token: str) -> str:
    """HTML autocontenido de la Console web.

    `auth_token` se conserva como parametro de compatibilidad con callers/tests
    antiguos, pero se ignora deliberadamente: el bearer no viaja en el HTML.
    """
    _ = auth_token
    return _TEMPLATE


_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nexo Console</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, sans-serif; margin: 0; background: #0f1115; color: #e6e6e6; }
  header { padding: 12px 20px; background: #161a22; border-bottom: 1px solid #2a2f3a;
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  header h1 { font-size: 18px; margin: 0; }
  header .note { font-size: 12px; color: #8a93a6; }
  header .spacer { flex: 1; }
  main { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 16px; max-width: 1200px; }
  section { background: #161a22; border: 1px solid #2a2f3a; border-radius: 8px; padding: 14px; }
  section.full { grid-column: 1 / -1; }
  section h2 { font-size: 14px; margin: 0 0 10px; color: #b8c0d0; }
  label { display: block; font-size: 12px; color: #8a93a6; margin: 8px 0 2px; }
  textarea, input, select { width: 100%; box-sizing: border-box; background: #0f1115; color: #e6e6e6;
    border: 1px solid #2a2f3a; border-radius: 6px; padding: 8px; font: inherit; }
  textarea { min-height: 64px; resize: vertical; }
  .row { display: flex; gap: 10px; }
  .row > div { flex: 1; }
  button { background: #2d6cdf; color: white; border: 0; border-radius: 6px; padding: 9px 14px;
    font: inherit; cursor: pointer; margin-top: 10px; }
  button.secondary { background: #2a2f3a; }
  button:disabled { opacity: .5; cursor: default; }
  .item { border: 1px solid #2a2f3a; border-radius: 6px; padding: 8px; margin: 8px 0; font-size: 13px; }
  .muted { color: #8a93a6; font-size: 12px; }
  pre { white-space: pre-wrap; word-break: break-word; background: #0b0d11; padding: 8px;
    border-radius: 6px; font-size: 12px; max-height: 320px; overflow: auto; }
  .pill { display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 10px;
    background: #2a2f3a; margin-left: 6px; }
  .badge { display: inline-block; font-size: 12px; font-weight: 600; padding: 2px 10px; border-radius: 10px;
    background: #2a2f3a; color: #e6e6e6; }
  .badge.idle, .badge.healthy { background: #214b34; color: #7ee0a8; }
  .badge.running { background: #1d3b66; color: #8fb6f0; }
  .badge.blocked { background: #5a2330; color: #f0909f; }
  .badge.degraded { background: #5a4520; color: #f0c98f; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
  .kpi { border: 1px solid #2a2f3a; border-radius: 6px; padding: 8px; }
  .kpi .v { font-size: 20px; font-weight: 600; }
  .kpi .l { font-size: 11px; color: #8a93a6; }
  .kpi.good .v { color: #7ee0a8; } .kpi.bad .v { color: #f0909f; } .kpi.warn .v { color: #f0c98f; }
  .kpi.neutral .v { color: #b8c0d0; }
  .license-summary { display: grid; gap: 8px; }
  .license-summary .line { display: flex; justify-content: space-between; gap: 12px; }
  .tree-row { display: grid; gap: 4px; }
  .tree-groups { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px; }
  .job-actions { display: flex; gap: 8px; flex-wrap: wrap; }
  .worktree-list { display: grid; gap: 4px; margin-top: 6px; }
  #overlay { position: fixed; inset: 0; background: rgba(0,0,0,.6); display: none;
    align-items: center; justify-content: center; }
  #overlay.show { display: flex; }
  .modal { background: #161a22; border: 1px solid #2a2f3a; border-radius: 8px; padding: 18px;
    width: min(460px, 92vw); }
  .modal h3 { margin: 0 0 8px; font-size: 15px; }
</style>
</head>
<body>
<header>
  <h1>Nexo Console</h1>
  <span class="badge" id="health">--</span>
  <div class="spacer"></div>
  <div class="note" id="conn">Local (loopback) · sesion autenticada server-side</div>
</header>
<main>
  <section class="full">
    <h2>Estado del runtime <button class="secondary" id="refresh" style="margin:0;float:right;padding:3px 9px">Refrescar</button></h2>
    <div id="kpis" class="kpis"><div class="muted">Cargando...</div></div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px">
      <div><h2>Mision activa</h2><div id="active"><div class="muted">Cargando...</div></div></div>
      <div><h2>Eventos recientes</h2><div id="events"><div class="muted">Cargando...</div></div></div>
    </div>
  </section>
  <section>
    <h2>Nueva mision</h2>
    <label for="objective">Objetivo</label>
    <textarea id="objective" placeholder="Describe la mision..."></textarea>
    <label for="mentions">Contexto (@file:ruta @folder:ruta @symbol:nombre)</label>
    <input id="mentions" placeholder="@file:src/auth.py @folder:tests/">
    <div class="row">
      <div><label for="model">Modelo</label><select id="model"></select></div>
      <div><label for="effort">Effort</label><select id="effort"></select></div>
    </div>
    <label><input type="checkbox" id="autonomous" style="width:auto"> Autonomo</label>
    <label for="worktree">Worktree gestionado (opcional)</label>
    <input id="worktree" placeholder="feature-x">
    <label><input type="checkbox" id="createWorktree" style="width:auto"> Crear worktree antes de enviar</label>
    <label for="worktreeBase">Base ref</label>
    <input id="worktreeBase" placeholder="HEAD">
    <div id="worktreesHint" class="muted worktree-list">Cargando worktrees...</div>
    <button id="submit">Enviar mision</button>
    <div id="submitResult" class="muted"></div>
  </section>
  <section>
    <h2>Licencia local</h2>
    <div id="license"><div class="muted">Cargando...</div></div>
    <label for="licenseInput">Licencia JSON</label>
    <textarea id="licenseInput" placeholder="Pega la licencia firmada..."></textarea>
    <button id="importLicense">Importar licencia</button>
    <label for="licenseClearToken">Token de limpieza</label>
    <input id="licenseClearToken" placeholder="CONFIRM-CLEAR-LICENSE" autocomplete="off">
    <button class="secondary" id="clearLicense">Limpiar licencia</button>
    <div id="licenseResult" class="muted"></div>
  </section>
  <section>
    <h2>Misiones</h2>
    <div id="jobs"><div class="muted">Cargando...</div></div>
  </section>
  <section>
    <h2>Skills del agente</h2>
    <div id="skills"><div class="muted">Cargando...</div></div>
  </section>
  <section>
    <h2>Aprobaciones pendientes</h2>
    <div id="approvals"><div class="muted">Cargando...</div></div>
  </section>
  <section class="full">
    <h2>Run tree</h2>
    <div id="runTree"><div class="muted">Cargando...</div></div>
  </section>
  <section>
    <h2>Diff propuesto</h2>
    <div id="diff"><div class="muted">Selecciona "Ver diff" en una mision.</div></div>
  </section>
</main>
<div id="overlay">
  <div class="modal">
    <h3>Aprobar accion sensible</h3>
    <div id="modalDetail" class="muted"></div>
    <label for="tokenInput">Token de confirmacion (confirm_strict)</label>
    <input id="tokenInput" placeholder="Pega el token exacto si la accion lo exige" autocomplete="off">
    <div class="muted" style="margin-top:6px">Las acciones sensibles exigen el token exacto; las de bajo riesgo se aprueban con el campo vacio.</div>
    <div id="modalResult" class="muted"></div>
    <div class="row">
      <button id="modalConfirm">Confirmar aprobacion</button>
      <button class="secondary" id="modalCancel">Cancelar</button>
    </div>
  </div>
</div>
<script>
(function () {
// NEXO-AUDIT-008: el bearer NO viaja en el HTML ni en browser storage. Vive
// solo en esta clausura hasta cerrar o recargar la pagina.
let bearerToken = "";
let pendingApproveId = "";
function setConnectionStatus(text) {
  const node = document.getElementById("conn");
  if (node) node.textContent = text;
}
function requestBearerToken() {
  if (bearerToken) return bearerToken;
  try {
    bearerToken = (window.prompt("Token de la API local (impreso por la CLI al arrancar):") || "").trim();
  } catch (e) {
    bearerToken = "";
  }
  setConnectionStatus(bearerToken ? "Local (loopback) · token en memoria de pagina" : "Local (loopback) · token requerido");
  return bearerToken;
}
async function api(method, path, body) {
  const token = requestBearerToken();
  if (!token) return { ok: false, status: 401, data: { error: "token requerido" } };
  const opts = { method, headers: { "Authorization": "Bearer " + token } };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null; try { data = text ? JSON.parse(text) : null; } catch (e) { data = { _raw: text }; }
  if (res.status === 401) {
    bearerToken = "";
    setConnectionStatus("Local (loopback) · token requerido");
  }
  return { ok: res.ok, status: res.status, data };
}
function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  if (attrs) for (const k in attrs) { if (k === "onclick") node.onclick = attrs[k]; else node.setAttribute(k, attrs[k]); }
  for (const kid of kids) node.append(kid && kid.nodeType ? kid : document.createTextNode(kid == null ? "" : String(kid)));
  return node;
}
function setText(id, t) { document.getElementById(id).textContent = t; }
async function loadCapabilities() {
  const r = await api("GET", "/context/capabilities");
  const model = document.getElementById("model"), effort = document.getElementById("effort");
  model.innerHTML = ""; effort.innerHTML = "";
  model.append(el("option", { value: "" }, "(default)"));
  if (r.ok && r.data) {
    (r.data.model_aliases || []).forEach(a => model.append(el("option", { value: a }, a)));
    effort.append(el("option", { value: "" }, "(default)"));
    (r.data.reasoning_efforts || []).forEach(e => effort.append(el("option", { value: e }, e)));
  }
}
async function loadWorktrees() {
  const box = document.getElementById("worktreesHint"); box.innerHTML = "";
  const r = await api("GET", "/worktrees");
  if (!r.ok || !r.data) {
    box.append(el("div", { class: "muted" }, "Worktrees no disponibles (" + r.status + ")."));
    return;
  }
  const items = r.data.worktrees || [];
  if (!items.length) {
    box.append(el("div", { class: "muted" }, "Sin worktrees locales; crea uno con /worktrees create y usa su artifacts.worktree.name."));
    return;
  }
  box.append(el("div", { class: "muted" }, "Snapshot read-only; escribe el name gestionado, no una ruta."));
  items.slice(0, 6).forEach(w => {
    const branch = w.branch || (w.detached ? "detached" : "sin rama");
    const marker = w.current ? "actual" : "worktree";
    box.append(el("div", { class: "muted" }, marker + ": " + branch + " · " + (w.path || "")));
  });
}
async function loadSkills() {
  const box = document.getElementById("skills"); box.innerHTML = "";
  const r = await api("GET", "/skills");
  if (!r.ok || !r.data) {
    box.append(el("div", { class: "muted" }, "Skills no disponibles (" + r.status + ")."));
    return;
  }
  const entries = r.data.entries || [];
  if (!entries.length) {
    box.append(el("div", { class: "muted" }, "Sin Skills declaradas."));
    return;
  }
  entries.slice(0, 20).forEach(skill => {
    const status = skill.status || "unknown";
    box.append(el("div", { class: "item" },
      el("b", null, skill.name || skill.id || "Skill"),
      el("span", { class: "pill" }, status),
      el("div", { class: "muted" }, (skill.version || "") + " · " + (skill.source || "")),
      el("div", { class: "muted" }, skill.description || "")));
  });
}
async function loadLicense() {
  const r = await api("GET", "/license/status");
  const box = document.getElementById("license"); box.innerHTML = "";
  if (!r.ok || !r.data) {
    box.append(el("div", { class: "muted" }, "No disponible (" + r.status + ")."));
    return;
  }
  const d = r.data || {};
  const ent = d.entitlements || {};
  const features = ent.features || {};
  const limits = ent.limits || {};
  const active = Object.keys(features).filter(k => features[k]).sort().slice(0, 8);
  const limitText = Object.keys(limits).sort().slice(0, 6).map(k => k + "=" + limits[k]).join(" · ");
  box.append(el("div", { class: "license-summary" },
    el("div", { class: "line" }, el("span", { class: "muted" }, "Edicion"), el("b", null, d.effective_edition || "free")),
    el("div", { class: "line" }, el("span", { class: "muted" }, "Estado"), el("span", { class: "badge " + (d.degraded_to_free ? "degraded" : "healthy") }, d.status || "free")),
    el("div", { class: "muted" }, "Fuente: " + (d.source || "default_free")),
    el("div", { class: "muted" }, limitText || "Sin limites declarados."),
    el("div", null, active.join(", ") || "Sin features activas.")
  ));
  const messages = Array.isArray(d.messages) ? d.messages : [];
  messages.forEach(msg => box.append(el("div", { class: "muted" }, msg)));
}
async function importLicense() {
  const raw = document.getElementById("licenseInput").value.trim();
  if (!raw) { setText("licenseResult", "Licencia requerida."); return; }
  const r = await api("POST", "/license/import", { license: raw });
  setText("licenseResult", r.ok ? "Licencia importada." : ("Error " + r.status + ": " + ((r.data && r.data.error) || "")));
  if (r.ok) { document.getElementById("licenseInput").value = ""; refresh(); }
}
async function clearLicense() {
  const token = document.getElementById("licenseClearToken").value.trim();
  const r = await api("POST", "/license/clear", { confirmation_token: token });
  setText("licenseResult", r.ok ? "Licencia limpiada." : ("Error " + r.status + ": " + ((r.data && r.data.error) || "")));
  if (r.ok) { document.getElementById("licenseClearToken").value = ""; refresh(); }
}
async function submitMission() {
  const btn = document.getElementById("submit"); btn.disabled = true;
  const body = {
    objective: document.getElementById("objective").value.trim(),
    mentions: document.getElementById("mentions").value.trim(),
    model_alias: document.getElementById("model").value,
    reasoning_effort: document.getElementById("effort").value,
    autonomous: document.getElementById("autonomous").checked,
  };
  const worktreeName = document.getElementById("worktree").value.trim();
  if (worktreeName) body.worktree_name = worktreeName;
  if (!body.objective) { setText("submitResult", "Objetivo requerido."); btn.disabled = false; return; }
  if (worktreeName && document.getElementById("createWorktree").checked) {
    const created = await createWorktreeFromForm(worktreeName);
    if (!created) { btn.disabled = false; return; }
  }
  const r = await api("POST", "/missions", body);
  setText("submitResult", r.ok ? ("Mision creada: " + (r.data.job_id || "?") + " (" + (r.data.status || "?") + ")")
                                : ("Error " + r.status + ": " + ((r.data && r.data.error) || "")));
  btn.disabled = false;
  if (r.ok) refresh();
}
// Grant per-accion de dos pasos: (1) POST sin grant -> el server emite un
// approval_grant_id no-adivinable/single-use ligado a la accion exacta; (2) POST
// con ese grant -> ejecuta. El token tecleado es solo la friccion de presencia
// humana en el cliente; NUNCA se envia como aprobacion.
async function submitWorktreeMutation(action) {
  const issued = await api("POST", "/worktrees", action);
  const grantId = issued.data && issued.data.approval_grant_id;
  if (!grantId) { return { ok: false, status: issued.status, data: issued.data }; }
  return await api("POST", "/worktrees", Object.assign({}, action, { approval_grant_id: grantId }));
}
async function createWorktreeFromForm(worktreeName) {
  const token = (window.prompt("Crear worktree requiere confirmacion estricta. Escribe exactamente: git worktree") || "").trim();
  if (token !== "git worktree") { setText("submitResult", "Creacion de worktree cancelada."); return false; }
  const baseRef = document.getElementById("worktreeBase").value.trim() || "HEAD";
  const r = await submitWorktreeMutation({
    action: "create",
    branch: worktreeName,
    name: worktreeName,
    base_ref: baseRef
  });
  if (!r.ok || !r.data || r.data.ok === false) {
    setText("submitResult", "No se pudo crear el worktree (" + r.status + "): " + ((r.data && (r.data.stderr || r.data.error || r.data.reason)) || ""));
    return false;
  }
  setText("submitResult", "Worktree creado: " + ((r.data.worktree && r.data.worktree.name) || worktreeName));
  await loadWorktrees();
  return true;
}
// Una sola lectura de /dashboard/data puebla observabilidad + tabla de misiones.
async function loadDashboard() {
  const r = await api("GET", "/dashboard/data");
  const d = (r.ok && r.data) || {};
  const badge = document.getElementById("health");
  const health = String(d.runtime_health || "--");
  badge.textContent = health; badge.className = "badge " + health;
  const kpis = document.getElementById("kpis"); kpis.innerHTML = "";
  const cards = d.kpi_cards || [];
  if (!cards.length) kpis.append(el("div", { class: "muted" }, "Sin metricas."));
  cards.forEach(c => kpis.append(el("div", { class: "kpi " + (c.tone || "") },
    el("div", { class: "v" }, c.value), el("div", { class: "l", title: c.help || "" }, c.label || ""))));
  const active = document.getElementById("active"); active.innerHTML = "";
  const m = d.active_mission || {};
  const TERMINAL_STATUSES = ["completed", "failed", "cancelled"];
  if (!m.job_id || TERMINAL_STATUSES.includes(m.status)) { active.append(el("div", { class: "muted" }, "Sin mision activa.")); }
  else {
    active.append(el("div", { class: "item" },
      el("b", null, m.short_id || m.job_id), el("span", { class: "pill" }, m.status || "?"),
      el("div", { class: "muted" }, m.objective || ""),
      el("div", null, "fase: " + (m.phase || m.mode || "n/a") + " · progreso: " + ((m.progress && m.progress.percent) || 0) + "%")));
  }
  const events = document.getElementById("events"); events.innerHTML = "";
  const evs = d.recent_events || [];
  if (!evs.length) events.append(el("div", { class: "muted" }, "Sin eventos."));
  evs.slice(-8).reverse().forEach(e => events.append(el("div", { class: "item" },
    el("b", null, e.event_type || "?"), el("span", { class: "pill" }, e.job_id || ""),
    el("div", { class: "muted" }, e.reason || e.status || ""))));
  const treeBox = document.getElementById("runTree"); treeBox.innerHTML = "";
  const runTree = d.run_tree || {};
  const treeJobs = runTree.jobs || [];
  const advanced = d.advanced_reports;
  if (advanced && advanced.available === false) {
    // Free: el servidor retira run_tree; se explica por que esta vacio (reason va como texto).
    treeBox.append(el("div", { class: "muted" }, "Reportes avanzados no incluidos en tu plan: el arbol de runs no esta disponible." + (advanced.reason ? " (" + advanced.reason + ")" : "")));
  } else if (!treeJobs.length) treeBox.append(el("div", { class: "muted" }, "Sin runs registrados."));
  treeJobs.slice(0, 8).forEach(mission => {
    const groups = el("div", { class: "tree-groups" });
    (mission.children || []).forEach(group => {
      groups.append(el("span", { class: "pill" }, (group.label || group.type || "?") + ": " + (group.status || "?") + " · " + ((group.children || []).length)));
    });
    treeBox.append(el("div", { class: "item tree-row" },
      el("div", null, el("b", null, mission.label || mission.id || "?"), el("span", { class: "pill" }, mission.status || "?"), el("span", { class: "pill" }, mission.mode || "?")),
      el("div", { class: "muted" }, mission.objective || ""),
      groups));
  });
  // Aprobaciones desde el view model (shape limpio: job_id/risk_class/reason/action),
  // no desde GET /approvals (que devuelve un array de job dicts sin esos campos top-level).
  const apprBox = document.getElementById("approvals"); apprBox.innerHTML = "";
  const appr = d.pending_approvals || [];
  if (!appr.length) apprBox.append(el("div", { class: "muted" }, "Ninguna pendiente."));
  appr.forEach(a => {
    const id = a.job_id || "?";
    const detail = (a.risk_class ? ("[" + a.risk_class + "] ") : "") + (a.action || a.reason || a.objective || "");
    apprBox.append(el("div", { class: "item" },
      el("b", null, a.short_id || id), el("div", { class: "muted" }, detail),
      el("button", { onclick: () => openApprove(id, detail) }, "Aprobar"),
      el("button", { class: "secondary", onclick: () => decideReject(id) }, "Rechazar")));
  });
  const box = document.getElementById("jobs"); box.innerHTML = "";
  const jobs = d.recent_missions || [];
  if (!jobs.length) { box.append(el("div", { class: "muted" }, "Sin misiones.")); return; }
  jobs.slice(0, 30).forEach(j => {
    const id = j.job_id || "?";
    const worktree = j.worktree || {};
    const cleanup = j.worktree_cleanup || {};
    const checkpoints = j.checkpoints || {};
    const worktreeName = worktree.name || cleanup.name || "";
    const cleanupText = cleanup.status === "pending_confirmation"
      ? "cleanup pendiente confirm_strict"
      : (cleanup.status ? ("cleanup: " + cleanup.status) : "");
    const meta = [
      worktreeName ? ("worktree=" + worktreeName) : "checkout principal",
      "checkpoints=" + (checkpoints.count || 0),
      cleanupText
    ].filter(Boolean).join(" · ");
    const actions = el("div", { class: "job-actions" },
      el("button", { class: "secondary", onclick: () => showDiff(id) }, "Ver diff"),
      el("button", { class: "secondary", onclick: () => showCheckpoints(id) }, "Checkpoints"));
    if (cleanup.status === "pending_confirmation") {
      actions.append(el("button", { class: "secondary", onclick: () => showCleanupHint(id, cleanup) }, "Cleanup"));
    }
    box.append(el("div", { class: "item" },
      el("b", null, j.short_id || id), el("span", { class: "pill" }, j.status || "?"),
      el("div", { class: "muted" }, j.objective || ""),
      el("div", { class: "muted" }, meta),
      actions));
  });
}
async function showDiff(id) {
  const box = document.getElementById("diff"); box.innerHTML = "";
  const r = await api("GET", "/missions/" + encodeURIComponent(id) + "/diff");
  if (!r.ok) { box.append(el("div", { class: "muted" }, "Sin diff (" + r.status + ").")); return; }
  const files = (r.data && r.data.files) || [];
  if (!files.length) { box.append(el("div", { class: "muted" }, "Sin cambios propuestos.")); return; }
  box.append(el("div", null, "Mision " + id + " — " + files.length + " archivo(s)"));
  files.forEach(f => box.append(el("div", { class: "item" },
    (f.path || "?") + " +" + (f.additions || 0) + "/-" + (f.deletions || 0),
    el("span", { class: "pill" }, f.risk_class || "?"),
    el("pre", null, f.hunks || ""))));
}
async function showCheckpoints(id) {
  const box = document.getElementById("diff"); box.innerHTML = "";
  const r = await api("GET", "/missions/" + encodeURIComponent(id) + "/checkpoints");
  if (!r.ok) { box.append(el("div", { class: "muted" }, "Sin checkpoints (" + r.status + ").")); return; }
  const data = r.data || {};
  box.append(el("div", null, "Checkpoints " + id + " — " + (data.count || 0)));
  box.append(el("div", { class: "muted" }, data.restore_note || ""));
  const checkpoints = data.checkpoints || [];
  if (!checkpoints.length) { box.append(el("div", { class: "muted" }, "Sin checkpoints persistidos.")); return; }
  checkpoints.slice(0, 20).forEach(c => box.append(el("div", { class: "item" },
    el("b", null, c.checkpoint_id || "?"),
    el("span", { class: "pill" }, c.phase || "?"),
    el("div", { class: "muted" }, c.summary || c.state_hash || ""))));
}
async function showCleanupHint(id, cleanup) {
  const name = (cleanup && cleanup.name) || "";
  const target = name || ((cleanup && cleanup.path) || "");
  const token = (cleanup && cleanup.confirmation_token) || "git worktree";
  if (!target) { setText("submitResult", "Cleanup sin target de worktree para " + id + "."); return; }
  const typed = (window.prompt("Cleanup de worktree preparado para " + (name || id) + ". Escribe exactamente: " + token) || "").trim();
  if (typed !== token) {
    setText("submitResult", "Cleanup preparado para " + (name || id) + ": confirma exactamente " + token + " cuando quieras ejecutarlo.");
    return;
  }
  const r = await submitWorktreeMutation({ action: "remove", target: target });
  setText("submitResult", r.ok ? ("Cleanup ejecutado para " + (name || id))
                                : ("Cleanup rechazado (" + r.status + "): " + ((r.data && (r.data.stderr || r.data.error || r.data.reason)) || "")));
  refresh();
}
function openApprove(id, detail) {
  pendingApproveId = id;
  setText("modalDetail", "Mision " + id + (detail ? (" — " + detail) : ""));
  setText("modalResult", "");
  document.getElementById("tokenInput").value = "";
  document.getElementById("overlay").classList.add("show");
}
function closeModal() { document.getElementById("overlay").classList.remove("show"); pendingApproveId = ""; }
async function confirmApprove() {
  if (!pendingApproveId) { closeModal(); return; }
  const token = document.getElementById("tokenInput").value.trim();
  const body = token ? { confirmation_token: token } : {};
  const r = await api("POST", "/approvals/" + encodeURIComponent(pendingApproveId) + "/approve", body);
  if (r.ok) { closeModal(); refresh(); }
  else { setText("modalResult", "Rechazado (" + r.status + "): " + ((r.data && r.data.error) || "token requerido o invalido")); }
}
async function decideReject(id) {
  const r = await api("POST", "/approvals/" + encodeURIComponent(id) + "/reject", {});
  if (!r.ok) setText("submitResult", "No se pudo rechazar " + id + " (" + r.status + ").");
  refresh();
}
function refresh() { loadDashboard(); loadLicense(); loadWorktrees(); loadSkills(); }
document.getElementById("submit").onclick = submitMission;
document.getElementById("refresh").onclick = refresh;
document.getElementById("importLicense").onclick = importLicense;
document.getElementById("clearLicense").onclick = clearLicense;
document.getElementById("modalConfirm").onclick = confirmApprove;
document.getElementById("modalCancel").onclick = closeModal;
loadCapabilities(); refresh();
setInterval(refresh, 10000);
})();
</script>
</body>
</html>
"""
