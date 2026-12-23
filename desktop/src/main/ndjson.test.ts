import { describe, expect, it } from "vitest";
import { NdjsonParser, normalizeAttachmentRef, normalizeBridgeEvent } from "./ndjson";

it("MCP conserva solo el SHA-256 de la evidencia y redacta credenciales", () => {
  const value = { type: "approval.action.result", id: "a", conversation_id: "c", result: {
    status: "approval_required", target_conversation_id: "c", approval_id: "grant", confirmation_token: "mcp write_file", expires_at: "2026-10-25T01:00:00Z",
    details: { payload_digest: "a".repeat(64), api_key: "sk-private-user-credential" },
  } };
  expect(normalizeBridgeEvent(value)).toBeNull();
  const result = normalizeBridgeEvent(value,
    false, false, false, false, false, false,
    false, false, false, false, false, false,
    false, false, false, false, false, false,
    false, false, false, false, false, true);
  expect(result).toMatchObject({ result: { details: { payload_digest: "a".repeat(64) } } });
  expect(JSON.stringify(result)).not.toContain("sk-private-user-credential");
});

it("grafo exige feature, conversacion e id y valida el progreso", () => {
  const value = { type: "graph.snapshot", id: "own", conversation_id: "a", snapshot: { nodes: [], edges: [] } };
  expect(normalizeBridgeEvent(value)).toBeNull();
  expect(normalizeBridgeEvent(value, false, false, false, true)).toEqual(value);
  expect(normalizeBridgeEvent({ ...value, id: undefined }, false, false, false, true)).toBeNull();
  expect(normalizeBridgeEvent({ ...value, conversation_id: "" }, false, false, false, true)).toBeNull();
  expect(normalizeBridgeEvent({ type: "graph.progress", id: "own", conversation_id: "a", phase: "invented" }, false, false, false, true)).toBeNull();
});

it("tool.result conserva argumentos confinados y duracion medida sin llaves sensibles", () => {
  const event = normalizeBridgeEvent({ type: "tool.result", conversation_id: "a", turn_id: "t1", name: "read_file",
    result: { status: "ok", args: { path: "src/app.py", max_chars: 20, api_key: "secret" }, duration_ms: 23 } });
  expect(event).toMatchObject({ result: { args: { path: "src/app.py", max_chars: 20 }, duration_ms: 23 } });
  expect(JSON.stringify(event)).not.toContain("api_key");
  const invalid = normalizeBridgeEvent({ type: "tool.result", conversation_id: "a", name: "read_file",
    result: { args: { path: "../secret" }, duration_ms: -1 } });
  expect(JSON.stringify(invalid)).not.toContain("../secret");
  expect(JSON.stringify(invalid)).not.toContain("duration_ms");
});

const validAttachment = { attachment_id: "att", conversation_id: "c", display_name: "resumé.bin", mime_type: "application/octet-stream", size_bytes: 1, sha256: "a".repeat(64), source: "drop", extraction_status: "metadata_only", created_at: "2026-01-01T00:00:00.123456789+00:00" } as const;
const requestTypes = ["hello", "chat", "approve", "reject", "cancel", "status", "conversation.list", "conversation.create", "conversation.activate", "conversation.get", "conversation.rename", "conversation.archive", "conversation.restore", "conversation.delete", "attachment.stage", "attachment.remove", "attachment.cancel", "attachment.thumbnail", "attachment.open", "attachment.reveal", "attachment.extraction", "model.list", "model.set", "effort.set", "commands.list", "credentials.list", "credentials.set", "credentials.delete", "parallelism.set", "permission.set", "working_directory.add", "project.open", "tool.run", "search.cancel", "shutdown"];
const eventTypes = ["ready", "ack", "busy", "turn.start", "phase", "draft.reset", "token", "approval", "message", "turn.end", "error", "status", "runtime.status", "queued_position", "conversation.catalog", "conversation.changed", "conversation.deleted", "conversation.scope", "conversation.history", "attachment.progress", "attachment.staged", "attachment.removed", "attachment.thumbnail.result", "attachment.opened", "attachment.revealed", "attachment.extraction.result", "model.catalog", "model.changed", "effort.changed", "commands.catalog", "credentials.catalog", "credential.changed", "parallelism.changed", "permission.warning", "permission.change", "tool.result", "activity", "log"];

describe("turn.details negociado y defensivo", () => {
  const details = { mission_mode: "BUILD", context_paths: ["app.py"], risk_class: "FILE_WRITE", risk_reason: "local", patch_id: "p1", changed_paths: ["app.py"], rollback_available: true, diff: "--- a/app.py\n+++ b/app.py", layers: [{ id: "context", summary: "Lectura real", facts: ["app.py"] }] };
  const event = { type: "turn.details", conversation_id: "c", turn_id: "t", details };
  const ready = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { turn_details: 1 } } };
  function parse(value: unknown) { return new NdjsonParser().push(`${JSON.stringify(ready)}\n${JSON.stringify(value)}\n`)[1]; }
  it("solo admite la feature anunciada y elimina campos ajenos", () => {
    expect(normalizeBridgeEvent(event)).toBeNull();
    const parsed = parse({ ...event, details: { ...details, unknown: "discard" } });
    expect(parsed).toMatchObject({ ok: true, event });
    expect(JSON.stringify(parsed)).not.toContain("discard");
  });
  it.each([
    { mission_mode: "ADMIN" }, { mission_mode: [] }, { rollback_available: "true" },
    { patch_id: null }, { context_paths: [7] }, { diff: "x".repeat(20001) },
    { layers: [{ id: "unknown", summary: "x", facts: [] }] },
    { layers: [details.layers[0], details.layers[0]] },
  ])("rechaza DTO invalido %j", (invalid) => {
    expect(parse({ ...event, details: { ...details, ...invalid } })).toMatchObject({ ok: false });
  });
  it("conserva code/count de capa, descarta un code desconocido sin perder el evento y rechaza tipos invalidos", () => {
    const layers = [{ id: "evidence", summary: "2 resultados de herramientas", code: "tool_results", count: 2, facts: [] }];
    expect(parse({ ...event, details: { ...details, layers } })).toMatchObject({ ok: true, event: { details: { layers } } });
    const future = parse({ ...event, details: { ...details, layers: [{ ...layers[0], code: "otro" }] } });
    expect(future).toMatchObject({ ok: true, event: { details: { layers: [{ id: "evidence", summary: "2 resultados de herramientas", count: 2 }] } } });
    expect(JSON.stringify(future)).not.toContain('"code"');
    const legacy = parse({ ...event, details: { ...details, layers: [{ id: "evidence", summary: "2 resultados de herramientas", facts: [] }] } });
    expect(legacy).toMatchObject({ ok: true, event: { details: { layers: [{ id: "evidence", summary: "2 resultados de herramientas", facts: [] }] } } });
    expect(parse({ ...event, details: { ...details, layers: [{ ...layers[0], code: 7 }] } })).toMatchObject({ ok: false });
    expect(parse({ ...event, details: { ...details, layers: [{ ...layers[0], count: -1 }] } })).toMatchObject({ ok: false });
  });
  it("rechaza identidad vacia y admite datos no observados como null", () => {
    expect(parse({ ...event, turn_id: "" })).toMatchObject({ ok: false });
    expect(parse({ ...event, details: { ...details, mission_mode: null, risk_class: null, risk_reason: null, patch_id: null, diff: null, rollback_available: false } })).toMatchObject({ ok: true });
  });
});

describe("NDJSON defensivo", () => {
  it("turn.routing requiere feature, hechos coherentes y metadatos seguros", () => {
    const routing = { type: "turn.routing", conversation_id: "a", turn_id: "t1", requested_model_id: "auto", effective_model_id: "ollama:local", fallback_chain: ["local_default"], reasons: ["Seleccion local"], cloud_used: false, cloud_status: "none", pinned_mode: null, effective_mode: "programacion", mode_observed: true, data_sent: [], call_count: 1, truncated: false };
    expect(normalizeBridgeEvent(routing)).toBeNull();
    const normalize = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, true);
    expect(normalize({ ...routing, unknown: "discard" })).toEqual(routing);
    for (const bad of [{ conversation_id: null }, { turn_id: "../other" }, { effective_mode: "PLAN" }, { pinned_mode: "admin" }, { mode_observed: "yes" }, { cloud_status: "unknown" }, { data_sent: ["prompt_text"] }, { cloud_used: true }, { call_count: -1 }, { call_count: 0 }, { effective_model_id: "openai:C:/Users/private" }, { reasons: ["password=hunter2"] }, { reasons: ["/home/user/private"] }, { fallback_chain: Array(65).fill("alias") }]) expect(normalize({ ...routing, ...bad })).toBeNull();
    expect(normalize({ ...routing, cloud_used: true, cloud_status: "unconfirmed", data_sent: ["prompt_text"] })).toBeTruthy();
    expect(normalize({ ...routing, cloud_status: "awaiting_approval" })).toBeTruthy();
    const parser = new NdjsonParser();
    const ready = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { turn_routing: 1 } } };
    expect(parser.push(`${JSON.stringify(ready)}\n${JSON.stringify(routing)}\n`).map((r) => r.ok)).toEqual([true, true]);
    parser.reset(); expect(parser.push(`${JSON.stringify(routing)}\n`)[0].ok).toBe(false);
  });
  it("cloud.policy.changed negocia feature, valida DTO y descarta metadata desconocida", () => {
    const policy = { project_id: "a".repeat(24), available: true, enabled: false, configured: false, inherits_global: true, consent_version: null, current_consent_version: "v1", accepted_at: null, updated_at: null, requires_reconsent: false, reason: null };
    const event = { type: "cloud.policy.changed", conversation_id: "a", id: "own", policy };
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(normalizeBridgeEvent({ ...event, policy: { ...policy, unknown: "discard" } }, false, false, false, false, false, true)).toEqual(event);
    for (const bad of [{ enabled: true }, { enabled: "yes" }, { inherits_global: false }, { project_id: "../other" }, { current_consent_version: "" }, { available: false }]) expect(normalizeBridgeEvent({ ...event, policy: { ...policy, ...bad } }, false, false, false, false, false, true)).toBeNull();
    expect(normalizeBridgeEvent({ ...event, conversation_id: null }, false, false, false, false, false, true)).toBeNull();
    const parser = new NdjsonParser();
    // The negotiated feature is reset along with all other features on restart.
    expect(parser.push(`${JSON.stringify(event)}\n`)[0].ok).toBe(false);
  });
  it("isolation.changed negocia feature, valida el DTO y descarta metadata desconocida", () => {
    const isolation = {
      preferences: { mode: "untrusted_only", provider: "auto", image: "python:3.12-slim", memory: "2g", cpus: "2", pids_limit: 256, session: "oneshot", host_on_approval: false },
      status: { kind: "none", provider: "none", available: false, real: false, can_execute: false, wrapper_ready: false, reason: null, risk_profile: null },
      restart_required: false, env_locked: [],
    };
    const event = { type: "isolation.changed", conversation_id: "a", id: "own", isolation };
    const on = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, true);
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(on({ ...event, isolation: { ...isolation, extra: "discard", status: { ...isolation.status, secret: "x" } } })).toEqual(event);
    const bads = [{ preferences: { ...isolation.preferences, mode: "PLAN" } }, { preferences: { ...isolation.preferences, provider: "x" } }, { preferences: { ...isolation.preferences, pids_limit: -1 } }, { preferences: { ...isolation.preferences, session: 1 } }, { preferences: { ...isolation.preferences, host_on_approval: "no" } },
      { status: { ...isolation.status, real: "yes" } }, { status: { ...isolation.status, reason: 3 } }, { restart_required: "no" }, { env_locked: "NEXO_SANDBOX_MODE" }, { env_locked: Array(17).fill("A") }];
    for (const bad of bads) expect(on({ ...event, isolation: { ...isolation, ...bad } })).toBeNull();
    expect(on({ ...event, conversation_id: null })).toBeNull();
    expect(new NdjsonParser().push(`${JSON.stringify(event)}\n`)[0].ok).toBe(false);
  });
  it("review.snapshot negocia feature, valida topes y reconstruye solo campos del contrato", () => {
    const review = { project_root: "/repo", git_available: true, reason: null, git: { branch: "main", staged: [], unstaged: ["a.py"], untracked: [], truncated: false, commits: ["abc inicio"] },
      worktrees: [{ path: "/repo", head: "", branch: "main", detached: false, bare: false, current: true, job_id: null, mission: null, job_status: null, cleanup: null, changes: 1, removable: false }], worktrees_truncated: false,
      conflicts: [], restore_points: [{ patch_id: "p1", turn_id: "t1", created_at: null, risk_class: null, changed_paths: ["a.py"], rollback_available: true, rollback_status: null, diff: null }] };
    const event = { type: "review.snapshot", conversation_id: "a", id: "own", review };
    const on = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, true);
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(on({ ...event, review: { ...review, foreign: 1, worktrees: [{ ...review.worktrees[0], secret: "x" }] } })).toEqual(event);
    for (const bad of [{ git: null }, { worktrees: Array(51).fill(review.worktrees[0]) }, { restore_points: [{ ...review.restore_points[0], patch_id: "" }] }, { conflicts: "x" }, { project_root: 3 }]) expect(on({ ...event, review: { ...review, ...bad } })).toBeNull();
    expect(on({ ...event, conversation_id: null })).toBeNull();
    expect(new NdjsonParser().push(`${JSON.stringify(event)}\n`)[0].ok).toBe(false);
    const plan = { target: "x", name: "x", path: "/r.worktrees/x", command: "git worktree remove /r.worktrees/x", status: "approval_required", approval_id: "hgrant_1", confirmation_token: "remove x", expires_at: "2026-10-22T10:10:00Z", returncode: null, stderr: null };
    const result = { type: "review.worktree.result", conversation_id: "a", id: "own", result: plan };
    expect(normalizeBridgeEvent(result)).toBeNull();
    expect(on({ ...result, result: { ...plan, extra: 1 } })).toEqual(result);
    const done = { ...plan, status: "removed", approval_id: null, confirmation_token: null, expires_at: null, returncode: 0, stderr: "" };
    expect(on({ ...result, result: done })).toEqual({ ...result, result: done });
    for (const bad of [{ status: "removed" }, { ...done, returncode: 1 }, { ...done, approval_id: "hgrant_1" }, { status: "forced" }, { target: "" }]) expect(on({ ...result, result: { ...plan, ...bad } })).toBeNull();
  });
  it("mission.snapshot negocia missions_view, admite null correlado y reconstruye solo el contrato", () => {
    const mission = { mission_id: "mission_0123456789ab", turn_id: "t1", job_id: null, goal: "Arreglar", status: "planning", phase: "planning", mode: null, active: true,
      started_at: "2026-10-22T10:00:00Z", updated_at: "2026-10-22T10:00:00Z", steps: [], steps_done: 0, step_limit: null, tree: [], approvals_pending: 0,
      approvals_auto: null, cloud_sends: null, files_modified: [], tests_run: [], worktree: null, summary: null, blocked_reason: null };
    const event = { type: "mission.snapshot", conversation_id: "a", mission };
    const on = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, false, true);
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(on({ ...event, mission: { ...mission, secret: "x", steps: [{ title: "a", detail: null, state: "done", extra: 1 }], steps_done: 1 } }))
      .toEqual({ ...event, mission: { ...mission, steps: [{ title: "a", detail: null, state: "done" }], steps_done: 1 } });
    expect(on({ ...event, id: "own", mission: null })).toEqual({ ...event, id: "own", mission: null });
    for (const bad of [{ mission_id: "job_1" }, { status: "running" }, { active: "yes" }, { step_limit: 0 }, { goal: "x".repeat(601) }]) expect(on({ ...event, mission: { ...mission, ...bad } })).toBeNull();
    expect(new NdjsonParser().push(`${JSON.stringify(event)}\n`)[0].ok).toBe(false);
  });
  it("memory.snapshot y observability.snapshot negocian su feature y descartan extras", () => {
    const memory = { operational: { available: true, failures: [], repairs: [], preferences: [] }, risk: [{ module: "a.py", score: 0.5, extra: 1 }],
      dream: { available: false, due: false, last_dream_at: null, seconds_until_due: null, turns_until_due: null, reasons: [] },
      index: { available: false, file_count: 0, chunk_count: 0, updated_at: null, truncated: false, semantic_search: false, embedding_backend: null } };
    const event = { type: "memory.snapshot", conversation_id: "a", id: "own", memory };
    const views = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, false, false, true, true);
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(views(event)).toEqual({ ...event, memory: { ...memory, risk: [{ module: "a.py", score: 0.5 }] } });
    expect(views({ ...event, memory: { ...memory, risk: [{ module: "a.py", score: 1.5 }] } })).toBeNull();
    const observability = { data_dir: "/d", activity_log: { available: false, lines: [], truncated: false }, egress: [], provider_egress_scope: "session",
      locks: [{ target: "a.py", owner_job_id: "j", mode: "write", state: "locked_write", expires_at: null, expired: false }], runs: [],
      metrics: { missions_total: 0, missions_completed: 0, missions_failed: 0, missions_blocked: 0, security_blocks: 0, estimated_tokens: 0, success_rate: 0, average_duration_seconds: 0, models: [] } };
    const obs = { type: "observability.snapshot", conversation_id: "a", id: "own", observability };
    expect(views(obs)).toEqual(obs);
    expect(views({ ...obs, observability: { ...observability, locks: [{ ...observability.locks[0], lock_token: "x" }] } })).toBeNull();
    expect(new NdjsonParser().push(`${JSON.stringify(obs)}\n`)[0].ok).toBe(false);
  });
  it("library.action.result requiere library_actions, valida el resultado y descarta extras", () => {
    const flags = Array.from({ length: 16 }, () => false);
    const on = (value: unknown) => normalizeBridgeEvent(value, ...(flags as []), true);
    const result = { action: "install_skill", status: "approval_required", item_id: "mi-skill", name: "Mi Skill", version: "1.0.0", digest_sha256: "a".repeat(64),
      size_bytes: 10, file_count: 3, tools: ["read_file"], trust_level: "declarative", approval_id: "g", confirmation_token: "install_skill mi-skill", expires_at: "2026-10-24T00:00:00Z" };
    const event = { type: "library.action.result", conversation_id: "a", id: "own", result };
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(on({ ...event, result: { ...result, path: "C:/secreto" } })).toEqual(event);
    expect(on({ ...event, result: { ...result, item_id: "../x" } })).toBeNull();
    expect(on({ ...event, result: { ...result, approval_id: null } })).toBeNull();
  });
  it("mission.catalog y mission.report requieren su feature y descartan extras", () => {
    const on = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, false, false, false, false, false, false, false, true);
    const row = { conversation_id: "a", conversation_title: "A", archived: false, mission_id: "mission_0123456789ab", goal: "g", status: "completed", updated_at: "2026-10-23", active: false };
    const catalog = { type: "mission.catalog", conversation_id: "a", id: "own", catalog: { missions: [row], next_offset: null, truncated: false } };
    expect(normalizeBridgeEvent(catalog)).toBeNull();
    expect(on({ ...catalog, catalog: { ...catalog.catalog, missions: [{ ...row, extra: 1 }] } })).toEqual(catalog);
    expect(on({ ...catalog, catalog: { ...catalog.catalog, missions: [{ ...row, mission_id: "../x" }] } })).toBeNull();
    const report = { type: "mission.report", conversation_id: "a", id: "own", report: { filename: "nexo-mission-mission_0123456789ab.md", content: "# x", truncated: false } };
    expect(on({ ...report, report: { ...report.report, path: "/etc" } })).toEqual(report);
    expect(on({ ...report, report: { ...report.report, filename: "../x.md" } })).toBeNull();
  });
  it("library y diagnostics negocian su feature, validan y descartan extras", () => {
    const on = (value: unknown) => normalizeBridgeEvent(value, false, false, false, false, false, false, false, false, false, false, false, true, true);
    const check = { name: "git", status: "OK", message: "ok", detail: null, optional: false };
    const progress = { type: "diagnostics.progress", conversation_id: "a", id: "own", check };
    expect(normalizeBridgeEvent(progress)).toBeNull();
    expect(on({ ...progress, check: { ...check, extra: 1 } })).toEqual(progress);
    const report = { type: "diagnostics.report", conversation_id: "a", id: "own", report: { kind: "doctor", status: "OK", checks: [check], json_path: null, markdown_path: null } };
    expect(on(report)).toEqual(report);
    expect(on({ ...report, report: { ...report.report, kind: "shell" } })).toBeNull();
    expect(on({ type: "library.snapshot", conversation_id: "a", id: "own", library: { project_root: "/r" } })).toBeNull();
  });
  it("mode.changed requiere feature y DTO coherente; descarta campos extras", () => {
    const event = { type: "mode.changed", id: "own", conversation_id: "a", mode: { control: "pinned", pinned_mode: "revision", effective_mode: null, foreign: "discard" } };
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(normalizeBridgeEvent(event, false, false, false, false, true)).toEqual({ ...event, mode: { control: "pinned", pinned_mode: "revision", effective_mode: null } });
    for (const mode of [{ control: "pinned", pinned_mode: null, effective_mode: null }, { control: "auto", pinned_mode: "revision", effective_mode: null }, { control: "pinned", pinned_mode: "PLAN", effective_mode: null }, { control: "auto", pinned_mode: null, effective_mode: "unknown" }]) {
      expect(normalizeBridgeEvent({ ...event, mode }, false, false, false, false, true)).toBeNull();
    }
  });
  it("rechaza evento conversacional sin conversation_id", () => {
    expect(normalizeBridgeEvent({ type: "token", turn_id: "t", draft_seq: 0, text: "x" })).toBeNull();
  });

  it("reconstruye attachment.staged batch exacto sin rutas privadas", () => {
    const event = normalizeBridgeEvent({
      type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "c",
      attachments: [{ attachment_id: "a", conversation_id: "c", display_name: "x.txt", mime_type: "text/plain", size_bytes: 1, sha256: "a".repeat(64), source: "picker", extraction_status: "ready", created_at: "2026-01-01T00:00:00Z", source_path: "C:\\secret.txt", file_url: "file:///secret" }],
    });
    expect(event).toMatchObject({ type: "attachment.staged", operation_id: "op", attachments: [{ attachment_id: "a", display_name: "x.txt" }] });
    expect(JSON.stringify(event)).not.toContain("secret"); expect(JSON.stringify(event)).not.toContain("file://");
  });

  it("rechaza ref cruzada y miniatura sobredimensionada", () => {
    expect(normalizeBridgeEvent({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [{ attachment_id: "x", conversation_id: "b", display_name: "x", mime_type: "text/plain", size_bytes: 1, sha256: "a", source: "drop", extraction_status: "ready", created_at: "now" }] })).toBeNull();
    expect(normalizeBridgeEvent({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [{ attachment_id: "x", conversation_id: "a", display_name: "x", mime_type: "text/plain", size_bytes: 1, sha256: "a", source: "filesystem", extraction_status: "ready", created_at: "now" }] })).toBeNull();
    expect(normalizeBridgeEvent({ type: "attachment.thumbnail.result", id: "r", conversation_id: "a", attachment_id: "x", thumbnail: { mime_type: "image/png", data_base64: "A".repeat(350_001) } })).toBeNull();
    expect(normalizeBridgeEvent({ type: "attachment.thumbnail.result", id: "r", conversation_id: "a", attachment_id: "x", thumbnail: { mime_type: "image/png", bytes_base64: "AA==" } })).toBeNull();
  });

  it("valida DTOs autoritativos sin aceptar taxonomia legacy", () => {
    const valid = normalizeBridgeEvent({ type: "conversation.catalog", conversations: [{ conversation_id: "c", title: "C", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "now", updated_at: "now", archived_at: null }], active_conversation_id: "c" });
    expect(valid?.type).toBe("conversation.catalog");
    expect(normalizeBridgeEvent({ type: "conversation.summary", summary: {} })).toBeNull();
    expect(normalizeBridgeEvent({ type: "parallelism.change", parallelism: 2 })).toBeNull();
  });

  it("aplica el cap tambien a una linea completa con newline", () => {
    const result = new NdjsonParser().push(`${"x".repeat(NdjsonParser.MAX_BUFFER + 1)}\n`);
    expect(result).toHaveLength(1); expect(result[0]?.ok).toBe(false);
  });

  it("allowlist cloud manifest elimina source_path/file URLs", () => {
    const destination = "https://api.anthropic.com/v1/messages";
    const event = normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: true, summary: "Enviar 2 adjuntos", job_id: "job", egress: { destination, retention: "request", delivery: "files", provider: "Anthropic", model: "claude-sonnet", manifests: [{ attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "request", delivery: "files", sha256: "a".repeat(64), source_path: "C:\\secret", file_url: "file:///secret" }] } });
    expect(event).toMatchObject({ type: "approval", egress: { destination, retention: "request", manifests: [{ display_name: "a.bin" }] } });
    expect(JSON.stringify(event)).not.toMatch(/source_path|file:\/\/|secret/u);
  });

  it("acepta manifest-only seguro y rechaza rutas, basename o SHA invalidos", () => {
    const destination = "https://api.anthropic.com/v1/messages";
    const item = { attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "sin persistencia", delivery: "upload", sha256: "b".repeat(64) };
    const base = { type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: false, summary: "Enviar", job_id: "job", egress: { destination, retention: "sin persistencia", delivery: "upload", provider: "Anthropic", model: "model-a", manifests: [item] } };
    expect(normalizeBridgeEvent(base)).toMatchObject({ egress: { manifests: [{ attachment_id: "a", destination }] } });
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, manifests: [{ ...item, display_name: "C:\\secret.bin" }] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, manifests: [{ ...item, sha256: "bb" }] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, destination: "file:///C:/secret" } })).toBeNull();
  });

  it("ready exige identidad, version y capacidades esenciales", () => {
    const ready = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { mission: 1, future_domain: 7 } }, source_path: "C:\\secret" };
    expect(normalizeBridgeEvent(ready)?.type).toBe("ready");
    expect(normalizeBridgeEvent(ready)).toEqual({ type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { mission: 1, future_domain: 7 } } });
    expect(normalizeBridgeEvent({ ...ready, contract: "otro" })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, core: { ...ready.capabilities.core, requests: requestTypes.slice(1) } } })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, core: { ...ready.capabilities.core, requests: [...requestTypes, "legacy"] } } })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, core: { ...ready.capabilities.core, events: [...eventTypes, "legacy"] } } })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, features: { bad_domain: 0 } } })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, processing: "async" } })).toBeNull();
    expect(normalizeBridgeEvent({ ...ready, capabilities: { ...ready.capabilities, injected: "drop" } })).toBeNull();
    const oldCapabilities = { streaming: true, network: false, processing: "threaded_cancelable", requests: requestTypes, events: eventTypes };
    expect(normalizeBridgeEvent({ ...ready, protocol: "0.5.0", capabilities: oldCapabilities })).toMatchObject({ protocol: "0.5.0", capabilities: { features: {} } });
    const withoutFeatures = { streaming: true, network: false, processing: "threaded_cancelable", core: ready.capabilities.core };
    expect(normalizeBridgeEvent({ ...ready, capabilities: withoutFeatures })).toMatchObject({ capabilities: { features: {} } });
  });

  it("solo acepta turn.outcome tras ready con la feature anunciada", () => {
    const parser = new NdjsonParser();
    const ready = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { turn_outcome: 1 } } };
    const outcome = JSON.stringify({ type: "turn.outcome", conversation_id: "c", turn_id: "t", outcome: "partial", recovery_actions: ["retry"] });
    expect(parser.push(`${JSON.stringify(ready)}\n${outcome}\n`).map((item) => item.ok && item.event.type)).toEqual(["ready", "turn.outcome"]);
    const legacy = new NdjsonParser();
    expect(legacy.push(`${JSON.stringify({ ...ready, capabilities: { ...ready.capabilities, features: {} } })}\n${outcome}\n`).map((item) => item.ok && item.event.type)).toEqual(["ready", false]);
  });

  it("solo acepta approval.* con la feature approvals y valida items de forma tolerante", () => {
    const ready = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { approvals: 1 } } };
    const item = { id: "tools:abc", source: "tools", kind: "tool", summary: "Herramienta pendiente: x", risk: "unknown", created_at: "2026-10-06T00:00:00+00:00", project_id: "p", session_id: "s", job_id: "", extra: "ignorado" };
    const list = JSON.stringify({ type: "approval.list.result", id: "r1", conversation_id: "c", items: [item] });
    const bad = JSON.stringify({ type: "approval.get.result", conversation_id: "c", item: { id: 3 } });
    const nul = JSON.stringify({ type: "approval.get.result", conversation_id: "c", item: null });
    const parser = new NdjsonParser();
    const out = parser.push(`${JSON.stringify(ready)}
${list}
${bad}
${nul}
`);
    expect(out.map((entry) => entry.ok && entry.event.type)).toEqual(["ready", "approval.list.result", false, "approval.get.result"]);
    const first = out[1];
    expect(first.ok && first.event.type === "approval.list.result" && Object.keys(first.event.items[0]!)).not.toContain("extra");
    const legacy = new NdjsonParser();
    expect(legacy.push(`${JSON.stringify({ ...ready, capabilities: { ...ready.capabilities, features: {} } })}
${list}
`).map((entry) => entry.ok && entry.event.type)).toEqual(["ready", false]);
  });

  it("liga la forma legacy al protocolo 0.5 y congela una copia de features", () => {
    const current = { type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: requestTypes, events: eventTypes }, features: { approvals: 1 } } };
    expect(normalizeBridgeEvent({ ...current, protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", requests: requestTypes, events: eventTypes } })).toBeNull();
    const legacy = { ...current, protocol: "0.5.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", requests: requestTypes, events: eventTypes } };
    expect(normalizeBridgeEvent(legacy)).not.toBeNull();
    const parsed = normalizeBridgeEvent(current);
    expect(parsed?.type).toBe("ready");
    if (parsed?.type === "ready") {
      expect(Object.isFrozen(parsed.capabilities.features)).toBe(true);
      expect(parsed.capabilities.features).not.toBe(current.capabilities.features);
    }
  });

  it("sanea progreso batch exacto y soporta total indeterminado", () => {
    const event = normalizeBridgeEvent({ type: "attachment.progress", id: "op", conversation_id: "c", operation_id: "op", progress: { item_index: 0, item_count: 2, name: "C:\\private\\x.bin", completed_bytes: 25, total_bytes: 100, status: "copying", source_path: "C:\\private\\x.bin", fraction: 0.25 } });
    expect(event).toEqual({ type: "attachment.progress", id: "op", conversation_id: "c", operation_id: "op", progress: { item_index: 0, item_count: 2, name: "x.bin", completed_bytes: 25, total_bytes: 100, status: "copying" } });
    expect(JSON.stringify(event)).not.toMatch(/private|source_path|fraction/u);
    expect(normalizeBridgeEvent({ type: "attachment.progress", id: "op", conversation_id: "c", operation_id: "op", progress: { item_index: 1, item_count: 2, name: "y.bin", status: "extracting" } })).toMatchObject({ progress: { item_index: 1, item_count: 2 } });
  });

  it("rechaza progreso legacy o fuera de rango", () => {
    const base = { type: "attachment.progress", id: "op", conversation_id: "c", operation_id: "op" };
    expect(normalizeBridgeEvent({ ...base, progress: 0.5 })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, progress: { item_index: 2, item_count: 2 } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, progress: { item_index: 0, item_count: 65 } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, progress: { item_index: 0, item_count: 1, completed_bytes: -1 } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, progress: { item_index: 0, item_count: 1, status: "uploading" } })).toBeNull();
  });

  it("valida catalogos publicos con enums y argumentos string", () => {
    const model = { target_id: "ollama:namespace/model", provider: "ollama", model: "namespace/model", display_name: "Modelo", origin: "configured", scope: "local", ready: true, capabilities: ["tools"] };
    expect(normalizeBridgeEvent({ type: "model.catalog", conversation_id: "c", models: [model] })).toMatchObject({ models: [{ origin: "configured", scope: "local" }] });
    expect(normalizeBridgeEvent({ type: "model.catalog", conversation_id: "c", models: [{ ...model, origin: "local" }] })).toBeNull();
    expect(normalizeBridgeEvent({ type: "model.catalog", conversation_id: "c", models: [{ ...model, scope: "global" }] })).toBeNull();
    const command = { name: "open", description: "Abre", usage: "/open <id>", arguments: ["id"], keywords: ["archivo"], available: true };
    expect(normalizeBridgeEvent({ type: "commands.catalog", conversation_id: "c", commands: [command] })).toMatchObject({ commands: [{ arguments: ["id"] }] });
    expect(normalizeBridgeEvent({ type: "commands.catalog", conversation_id: "c", commands: [{ ...command, arguments: [{ name: "id" }] }] })).toBeNull();
    const credential = { name: "OPENAI_API_KEY", hint: "", storage: "keyring", source: "store", updated_at: "2026-01-01T00:00:00Z", profiles: ["openai"] };
    expect(normalizeBridgeEvent({ type: "credentials.catalog", conversation_id: "c", credentials: [credential] })).toMatchObject({ credentials: [{ name: "OPENAI_API_KEY", hint: "" }] });
    expect(normalizeBridgeEvent({ type: "credentials.catalog", conversation_id: "c", credentials: [{ ...credential, hint: "sk...1234 (16 chars)" }] })).toBeNull();
    expect(normalizeBridgeEvent({ type: "credentials.catalog", conversation_id: "c", credentials: [{ ...credential, hint: "raw-secret-must-not-cross" }] })).toBeNull();
  });

  it("rechaza AttachmentRef corrupto sin recortar, convertir ni reparar", () => {
    expect(normalizeAttachmentRef({ ...validAttachment, size_bytes: 0 })).toMatchObject({ size_bytes: 0 });
    expect(normalizeAttachmentRef({ ...validAttachment, size_bytes: Number.MAX_SAFE_INTEGER })).toMatchObject({ size_bytes: Number.MAX_SAFE_INTEGER });
    expect(normalizeAttachmentRef({ ...validAttachment, display_name: "token.txt" })).toMatchObject({ display_name: "token.txt" });
    expect(normalizeAttachmentRef({ ...validAttachment, display_name: `${"a".repeat(246)}.bin` })).toMatchObject({ display_name: `${"a".repeat(246)}.bin` });
    for (const size_bytes of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) expect(normalizeAttachmentRef({ ...validAttachment, size_bytes })).toBeNull();
    for (const sha256 of ["a".repeat(63), "a".repeat(65), "g".repeat(64)]) expect(normalizeAttachmentRef({ ...validAttachment, sha256 })).toBeNull();
    for (const display_name of ["C:\\ruta.txt", "/home/ruta", "file:///tmp/x", "safe\u202Etxt", "safe\u0085txt", ".", "..", " x.bin", "x.bin ", "x".repeat(256)]) expect(normalizeAttachmentRef({ ...validAttachment, display_name })).toBeNull();
    for (const mime_type of ["text", "text/plain; charset=utf-8", "", `text/${"x".repeat(201)}`, "text/pla\u202Ein"]) expect(normalizeAttachmentRef({ ...validAttachment, mime_type })).toBeNull();
    for (const extraction_status of ["Ready", "a-b", "x".repeat(65), "safe\u202E"]) expect(normalizeAttachmentRef({ ...validAttachment, extraction_status })).toBeNull();
    for (const created_at of ["now", "2026-01-01", "2026-01-01T00:00:00", "2026-01-01T00:00:00.1234567890Z", "0000-01-01T00:00:00Z", "2026-02-30T00:00:00Z", "2026-01-01T25:00:00Z", "2026-01-01T00:00:00+24:00"]) expect(normalizeAttachmentRef({ ...validAttachment, created_at })).toBeNull();
  });

  it("cloud exige una sola coleccion canonica, 1..64 e identidad coherente", () => {
    const item = { attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination: "https://api.anthropic.com/v1/messages", retention: "request_only", delivery: "multipart", sha256: "b".repeat(64) };
    const egress = { destination: item.destination, retention: item.retention, delivery: item.delivery, provider: "Anthropic", model: "model-a", manifests: [item] };
    const approval = { type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: true, summary: "Enviar", job_id: "job", egress };
    expect(normalizeBridgeEvent(approval)).toMatchObject({ egress: { manifests: [{ attachment_id: "a" }] } });
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, attachments: [item] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: [] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: Array.from({ length: 65 }, (_, index) => ({ ...item, attachment_id: `a${index}` })) } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: [item, item] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, request_id: {} } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, attempt_id: "bad id" } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: [{ ...item, retention: "forever" }] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: [{ ...item, provider: "otro" }] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...approval, egress: { ...egress, manifests: [{ ...item, model: "otro" }] } })).toBeNull();
  });

  it("cloud reconstruye top-level exacto y no cruza files, diff ni summary sensible", () => {
    const destination = "https://api.anthropic.com/v1/messages";
    const item = { attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "request", delivery: "files", sha256: "b".repeat(64), source_path: "C:\\private\\a.bin" };
    const base = { type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: true, summary: "Enviar un adjunto", job_id: "job", files: ["C:\\private\\a.bin"], diff: "secret diff", private_path: "/home/private", egress: { destination, retention: "request", delivery: "files", provider: "Anthropic", model: "anthropic:claude/sonnet-5+tools", manifests: [item], source_path: "C:\\private" } };
    const event = normalizeBridgeEvent(base);
    expect(event).toEqual({ type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: true, summary: "Enviar un adjunto", job_id: "job", egress: { destination, retention: "request", delivery: "files", provider: "Anthropic", model: "anthropic:claude/sonnet-5+tools", manifests: [{ attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "request", delivery: "files", sha256: "b".repeat(64) }] } });
    expect(JSON.stringify(event)).not.toMatch(/private|source_path|secret diff/u);
    for (const summary of ["C:\\private\\a.bin", "/home/private/a.bin", "/custom-root/private", "Ruta:/home/private/a.bin", "path=C:/Users/private", "file%3A%2F%2Fprivate", "Bearer abc", "x".repeat(501), "safe\u202Ebad"]) {
      expect(normalizeBridgeEvent({ ...base, summary })).toBeNull();
    }
  });

  it("IDs de modelo admiten namespace pero rechazan URI, roots, drives y secretos", () => {
    const model = { target_id: "anthropic:claude/sonnet-5+tools", provider: "anthropic", model: "claude/sonnet-5+tools", display_name: "Modelo", origin: "configured", scope: "cloud", ready: true, capabilities: [] };
    expect(normalizeBridgeEvent({ type: "model.catalog", conversation_id: "c", models: [model] })).toMatchObject({ models: [{ target_id: model.target_id }] });
    for (const target_id of ["https://example.com/model", "https:example/model", "file:C:/private/model", "provider:C:/model", "provider:/model", "provider/C:secret", "provider/root/model", "provider/home/model", "provider\\model", "provider model", "provider/../model", "provider/token/model", "provider\u202Emodel", "/root/model"]) {
      expect(normalizeBridgeEvent({ type: "model.catalog", conversation_id: "c", models: [{ ...model, target_id }] })).toBeNull();
    }
  });

  it("cloud rechaza secretos, bidi, rutas y destinos URL ambiguos", () => {
    const item = { attachment_id: "a", display_name: "a.bin", size_bytes: 1, media_type: "application/octet-stream", destination: "https://api.anthropic.com/v1/messages", retention: "request_only", delivery: "content", sha256: "b".repeat(64) };
    const base = { type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "Enviar", job_id: "job", egress: { destination: item.destination, retention: item.retention, delivery: item.delivery, provider: "Anthropic", model: "model-a", attachments: [item] } };
    for (const destination of ["Bearer abc", "token=abc", "api_key:abc", "safe\u202Ename", "C:\\secret", "/home/secret", "file:///tmp/x", "https://user:pass@example.com/x", "https://@example.com/v1/x", "https://:@example.com/v1/x", "https://example.com/x?", "https://example.com/x#", "https://example.com/x?q=1", "https://example.com/x#frag", "https://api.anthropic.com/%252e%252e/private", "https://api.anthropic.com/../private", "https://api.anthropic.com/home/usuario/.ssh", "https://api.anthropic.com/Users/usuario", "https://api.anthropic.com/root/x", "https://api.anthropic.com/etc/passwd", "https://api.anthropic.com/tmp/x", "https://api.anthropic.com/v0/messages", "https://api.anthropic.com/v1/C:secret", "https://api.anthropic.com/v1//messages"]) {
      expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, destination, attachments: [{ ...item, destination }] } })).toBeNull();
    }
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, provider: "token=abc" } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, provider: "api_key" } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, model: "model\u202E-a" } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, retention: "secret=abc", attachments: [{ ...item, retention: "secret=abc" }] } })).toBeNull();
    expect(normalizeBridgeEvent({ ...base, egress: { ...base.egress, attachments: [{ ...item, display_name: "api_key=sk-123.bin" }] } })).toBeNull();
  });

  it("cloud_fallback acepta egress de texto con attachments vacio y destino HTTPS seguro", () => {
    const egress = { destination: "https://api.anthropic.com/v1/messages", retention: "request", delivery: "content", provider: "Anthropic", model: "claude-sonnet", attachments: [] };
    const event = normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "Enviar texto", job_id: "job", egress });
    expect(event).toMatchObject({ type: "approval", kind: "cloud_fallback", egress: { ...egress, attachments: [] } });
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "Enviar", job_id: "job", egress: { ...egress, manifests: [] } })).toBeNull();
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "provider_egress", confirm_strict: true, summary: "Enviar", job_id: "job", egress: { ...egress, manifests: [], attachments: undefined } })).toBeNull();
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "QA", job_id: "job", egress: { ...egress, destination: "http://127.0.0.1:11434/v1/chat" } })).toMatchObject({ egress: { destination: "http://127.0.0.1:11434/v1/chat" } });
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "QA", job_id: "job", egress: { ...egress, destination: "http://127.0.0.2:8080/v1/chat" } })).toMatchObject({ egress: { destination: "http://127.0.0.2:8080/v1/chat" } });
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "No LAN", job_id: "job", egress: { ...egress, destination: "http://192.168.1.2:8080/v1/chat" } })).toBeNull();
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "cloud_fallback", confirm_strict: true, summary: "Root", job_id: "job", egress: { ...egress, destination: "https://api.anthropic.com" } })).toMatchObject({ egress: { destination: "https://api.anthropic.com" } });
  });

  it("reconstruye eventos opacos por allowlist y no cruza extras o valores sensibles", () => {
    const poison = { source_path: "C:\\secret", inline_data: "data:text/plain;base64,QQ==", api_key: "api_key=secret" };
    expect(normalizeBridgeEvent({ type: "ack", id: "r", conversation_id: "c", operation_id: "op", ...poison })).toEqual({ type: "ack", id: "r", conversation_id: "c", operation_id: "op" });
    expect(normalizeBridgeEvent({ type: "ack", id: null, conversation_id: "c" })).toEqual({ type: "ack", conversation_id: "c" });
    expect(normalizeBridgeEvent({ type: "ack", conversation_id: "c" })).toEqual({ type: "ack", conversation_id: "c" });
    expect(normalizeBridgeEvent({ type: "ack", id: null })).toEqual({ type: "ack" });
    expect(normalizeBridgeEvent({ type: "busy", id: null, conversation_id: "c" })).toEqual({ type: "busy", conversation_id: "c" });
    expect(normalizeBridgeEvent({ type: "error", message: "fail", id: null })).toEqual({ type: "error", message: "fail" });
    expect(normalizeBridgeEvent({ type: "turn.start", conversation_id: "c", turn_id: "t", ...poison })).toEqual({ type: "turn.start", conversation_id: "c", turn_id: "t" });
    expect(normalizeBridgeEvent({ type: "phase", conversation_id: "c", turn_id: "t", stage: "run", message: "ok", iteration: 1, ...poison })).toEqual({ type: "phase", conversation_id: "c", turn_id: "t", stage: "run", message: "ok", iteration: 1 });
    expect(normalizeBridgeEvent({ type: "draft.reset", conversation_id: "c", turn_id: "t", draft_seq: 2, ...poison })).toEqual({ type: "draft.reset", conversation_id: "c", turn_id: "t", draft_seq: 2 });
    expect(normalizeBridgeEvent({ type: "token", conversation_id: "c", turn_id: "t", draft_seq: 2, text: "literal C:\\usuario", ...poison })).toMatchObject({ text: "literal C:\\usuario" });
    expect(normalizeBridgeEvent({ type: "message", conversation_id: "c", turn_id: "t", text: "literal /home/usuario", ...poison })).toMatchObject({ text: "literal /home/usuario" });
    expect(normalizeBridgeEvent({ type: "turn.end", conversation_id: "c", turn_id: "t", status: "ok", ...poison })).toEqual({ type: "turn.end", conversation_id: "c", turn_id: "t", status: "ok" });
    expect(normalizeBridgeEvent({ type: "log", level: "info", message: "ok", ...poison })).toEqual({ type: "log", level: "info", message: "ok" });
    const scope = normalizeBridgeEvent({ type: "conversation.scope", conversation_id: "c", scope: { conversation_id: "c", schema: "nexo.scope", schema_version: 1, project_id: null, scratch_directory: "C:\\Nexo\\scratch", primary_working_directory: null, additional_working_directories: [], permission_mode: "ask", automatic_warning_accepted: false, active_search_ids: [], interrupted_job_id: null, working_directories: [], ...poison }, ...poison });
    expect(scope).toMatchObject({ type: "conversation.scope", scope: { conversation_id: "c", scratch_directory: "C:\\Nexo\\scratch" } });
    expect(JSON.stringify(scope)).not.toMatch(/source_path|inline_data|api_key/u);
    const tool = normalizeBridgeEvent({ type: "tool.result", conversation_id: "c", id: "r", turn_id: "t", name: "read_file", result: { status: "ok", output: "linea 1\nlinea 2", requires_approval: true, approval_id: "approval-1", confirmation_token: "open_as_project C:\\repo", artifacts: { path: "src/a.ts", extractor: "text", ...poison }, ...poison }, ...poison });
    expect(tool).toMatchObject({ type: "tool.result", result: { status: "ok", confirmation_token: "open_as_project C:\\repo", artifacts: { path: "src/a.ts" } } });
    expect(JSON.stringify(tool)).not.toMatch(/source_path|inline_data|api_key/u);
    const activity = normalizeBridgeEvent({ type: "activity", conversation_id: "c", kind: "sensitive_file_read", payload: { path: "C:\\repo\\a.ts", status: "pending", ...poison }, ...poison });
    expect(activity).toMatchObject({ type: "activity", payload: { path: "C:\\repo\\a.ts", status: "pending" } });
    const arbitrary = normalizeBridgeEvent({ type: "tool.result", conversation_id: "c", id: "r2", name: "arbitrary_tool", result: { artifacts: { path: "relative/secret.txt", results: [{ path: "other/private.txt" }] } } });
    expect(JSON.stringify(arbitrary)).not.toMatch(/relative\/secret|other\/private/u);
    expect(normalizeBridgeEvent({ type: "permission.warning", conversation_id: "c", mode: "automatic", warning: "Confirma", ...poison })).toEqual({ type: "permission.warning", conversation_id: "c", mode: "automatic", warning: "Confirma" });
    expect(normalizeBridgeEvent({ type: "permission.change", conversation_id: "c", mode: "automatic", status: "requires_decision", choices: ["interrupt_now", "next_turn"], ...poison })).toEqual({ type: "permission.change", conversation_id: "c", mode: "automatic", status: "requires_decision", choices: ["interrupt_now", "next_turn"] });
    expect(normalizeBridgeEvent({ type: "activity", conversation_id: "c", kind: "safe\u202Ebad", payload: {} })).toBeNull();
    expect(normalizeBridgeEvent({ type: "tool.result", conversation_id: "c", name: "safe\u202Ebad", result: {} })).toBeNull();
    expect(normalizeBridgeEvent({ type: "permission.warning", conversation_id: "c", mode: "automatic", warning: "Bearer abc" })).toBeNull();
    expect(normalizeBridgeEvent({ type: "phase", conversation_id: "c", turn_id: "t", stage: "run", message: "Bearer abc", iteration: 1 })).toBeNull();
    expect(normalizeBridgeEvent({ type: "approval", conversation_id: "c", turn_id: "t", kind: "patch", confirm_strict: true, confirmation_token: "safe\u202Ebad", summary: "Confirma" })).toBeNull();
  });

  it("status sanea nested y extraction falla cerrado ante paths, inline o secretos", () => {
    const status = normalizeBridgeEvent({ type: "status", conversation_id: "c", snapshot: { state: "idle", nested: { safe: true, source_path: "C:\\secret", sourcePath: "relative/secret", accessToken: "abc", inlineData: "blob", api_key: "api_key=x", inline_data: "blob", ["safe\u202Ekey"]: true }, values: [1, Number.POSITIVE_INFINITY, "ok"] } });
    expect(status).toEqual({ type: "status", conversation_id: "c", snapshot: { state: "idle", nested: { safe: true }, values: [1, "ok"] } });
    const base = { type: "attachment.extraction.result", id: "r", conversation_id: "c", attachment_id: "a" };
    expect(normalizeBridgeEvent({ ...base, extraction: { status: "ok", text: "contenido" } })).toMatchObject({ extraction: { status: "ok", text: "contenido" } });
    for (const extraction of [{ source_path: "C:\\secret" }, { sourcePath: "private/folder/file.txt" }, { inline_data: "abc" }, { inlineData: "abc" }, { accessToken: "abc" }, { filePath: "relative/secret" }, { api_key: "api_key=x" }, { ["safe\u202Ekey"]: true }, { text: "Bearer abc" }, { text: "file:///tmp/x" }, { display_name: "mailto:user@example.com" }, { text: "javascript:alert(1)" }, { text: "safe\u202Ebad" }, { list: ["/home/private"] }]) expect(normalizeBridgeEvent({ ...base, extraction })).toBeNull();
    const polluted = JSON.parse('{"__proto__":{"polluted":true}}') as Record<string, unknown>;
    expect(normalizeBridgeEvent({ ...base, extraction: polluted })).toBeNull();
    expect(({} as { polluted?: boolean }).polluted).toBeUndefined();
  });

  it("extraction acepta la proyeccion real del runtime (MIME, texto con '/', redaccion) y falla cerrado ante lo demas", () => {
    const base = { type: "attachment.extraction.result", id: "desktop-attachment-1", conversation_id: "c", attachment_id: "att-a" };
    // Forma exacta de nexo/bridge/production_services.py:extraction tras _protocol_safe_attachment_payload.
    const real = { status: "extracted", text: "Informe 1/2/2026 y/o https://example.com/a/b\nNota: password=[REDACTED] Authorization=[REDACTED] [REDACTED_TOKEN]", display_name: "manual.txt", mime_type: "text/plain", size_bytes: 16, extractor: "text", degraded: false, degraded_reason: "", warnings: [] };
    expect(normalizeBridgeEvent({ ...base, extraction: real })).toEqual({ ...base, extraction: real });
    const image = { status: "metadata_only", text: "width: 2\nheight: 2", display_name: "foto.png", mime_type: "image/png", size_bytes: 70, extractor: "image_metadata", degraded: true, degraded_reason: "Pillow/OCR no disponibles; se muestran solo metadatos verificables.", warnings: ["Extraccion OOXML basica; no interpreta formulas."] };
    expect(normalizeBridgeEvent({ ...base, extraction: image })).toEqual({ ...base, extraction: image });
    for (const bad of [
      { mime_type: "text/plain; charset=utf-8" }, { mime_type: "../../x" }, { mime_type: "text" }, { mime_type: 1 },
      { status: "Extracted" }, { status: "ok\u202E" }, { extractor: "a/b" }, { size_bytes: -1 }, { size_bytes: 1.5 }, { degraded: "no" },
      { text: "ver /home/user/secreto" }, { text: "C:\\Users\\x\\a.txt" }, { text: "\\\\srv\\share" }, { text: "password=hunter2" }, { text: "Bearer abcdef" },
      { text: "data:text/html;base64,AAAA" }, { text: "https://u:p@example.com/" }, { text: "https://example.com/?token=x" }, { text: "x".repeat(140_001) }, { text: "a\u0000b" },
      { degraded_reason: "ver /home/user/x" }, { degraded_reason: "x".repeat(2_001) }, { warnings: ["/etc/passwd"] }, { warnings: "texto" }, { warnings: [1] },
      { display_name: "dir/x.txt" }, { sourcePath: "x" },
    ]) expect(normalizeBridgeEvent({ ...base, extraction: { ...real, ...bad } })).toBeNull();
  });
});
