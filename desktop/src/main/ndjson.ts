import { isApprovalActionResult } from "../shared/protocol";
import { isMemoryActionResult } from "../shared/protocol";
import { isModelActionResult } from "../shared/protocol";
import { isReleaseChannelResult, pickReleaseChannelResult } from "../shared/protocol";
import { isMissionExtrasSnapshot, pickMissionExtrasSnapshot } from "../shared/protocol";
// Enmarcado NDJSON del canal stdio del sidecar (un objeto JSON por linea).
//
// - Lectura: se bufferiza el stdout del sidecar y se parte por "\n"; cada linea
//   no vacia se parsea a un BridgeEvent. Una linea invalida NO tumba el parser
//   (fail-soft): se devuelve como error para que el llamador la registre SOLO en
//   el log, nunca como contenido para el renderer.
// - Escritura: cada request se serializa como `JSON.stringify(req) + "\n"`.
//
// Espeja el framing de `nexo/bridge/protocol.py` (mismo contrato): limpia un
// BOM al frente de la linea si aparece (clientes Windows) y tolera CRLF.

import type { AttachmentProgress, AttachmentRef, BridgeEvent, BridgeRequest, ConversationSummary, CredentialDescriptor, EventType, ModelTarget, PublicCommandDescriptor } from "../shared/protocol";
import type { ApprovalItem, HistoryMessage, HistoryTurnTrace, TurnOutcomeEvent } from "../shared/protocol";
import { isTurnModeState, isTurnMode, isProjectCloudPolicy, isIsolationView, pickIsolationView, isReviewSnapshot, isReviewWorktreeRemoval, pickReviewSnapshot, isMissionProjection, pickMissionProjection, isMissionCatalog, pickMissionCatalog, isMissionReport, pickMissionReport, isMemoryView, pickMemoryView, isObservabilityView, pickObservabilityView, isLibraryView, pickLibraryView, isDiagnosticsView, pickDiagnosticsView, isDiagnosticsActionResult, pickDiagnosticsActionResult, isLibraryActionResult, pickLibraryActionResult, isDiagnosticsCheck, pickDiagnosticsCheck, isDiagnosticsReport, pickDiagnosticsReport, CLOUD_DATA_CATEGORIES, CLOUD_ROUTING_STATUSES, type CloudRoutingStatus, type CloudDataCategory } from "../shared/protocol";
import { CONTRACT_NAME, CORE_EVENT_TYPES, EVENT_TYPES as EVENT_TYPE_LIST, MAX_ATTACHMENT_IDS, PROTOCOL_VERSION, REQUEST_TYPES, isMissionMode, isReasoningEffort, isRuntimeStatus, isTurnLayerCode } from "../shared/protocol";

const BOM = "﻿";
const TURN_OUTCOMES = ["ok", "partial", "needs_input", "provider_unavailable", "validation_blocked", "unsafe"] as const;
const RECOVERY_ACTIONS = ["retry", "use_more_capable_model", "configure_provider", "provide_input", "view_diagnostic"] as const;

// Resultado de parsear una linea: o un evento valido, o el texto crudo + error.
export type ParsedLine =
  | { ok: true; event: BridgeEvent }
  | { ok: false; line: string; error: Error };

// Serializa un request del renderer a una linea NDJSON lista para stdin.
export function encodeRequest(request: BridgeRequest): string {
  return JSON.stringify(request) + "\n";
}

// Acumula chunks del stdout y emite lineas completas ya parseadas.
export class NdjsonParser {
  // Cap defensivo del buffer parcial: una linea sin '\n' no debe crecer sin
  // limite en el proceso main (sidecar local pero un emit descontrolado picaria
  // memoria).
  static readonly MAX_BUFFER = 8 * 1024 * 1024; // 8 MB
  private buffer = "";
  private features: Record<string, number> = {};

  // Empuja un chunk (string, con el stream en utf8) y devuelve las lineas
  // completas encontradas. Guarda el resto parcial para el proximo chunk.
  push(chunk: string): ParsedLine[] {
    this.buffer += chunk;
    const out: ParsedLine[] = [];
    let newlineIndex = this.buffer.indexOf("\n");
    while (newlineIndex >= 0) {
      const rawLine = this.buffer.slice(0, newlineIndex);
      this.buffer = this.buffer.slice(newlineIndex + 1);
      const line = normalizeLine(rawLine);
      if (line) {
        const parsed = parseLine(line, this.features.turn_outcome === 1, this.features.approvals === 1, this.features.turn_details === 1, this.features.code_graph === 1, this.features.response_modes === 1, this.features.project_cloud_policy === 1, this.features.turn_routing === 1, this.features.review === 1, this.features.missions_view === 1, this.features.memory_view === 1, this.features.observability_view === 1, this.features.library_view === 1, this.features.diagnostics_view === 1, this.features.history_view === 1, this.features.mission_catalog === 1, this.features.diagnostics_actions === 1, this.features.library_actions === 1, this.features.mission_extras === 1, this.features.process_output === 1, this.features.isolation_settings === 1, this.features.model_management === 1, this.features.memory_actions === 1, this.features.mission_controls === 1, this.features.approval_controls === 1, this.features.release_channel === 1);
        out.push(parsed);
        if (parsed.ok && parsed.event.type === "ready") this.features = parsed.event.capabilities.features;
      }
      newlineIndex = this.buffer.indexOf("\n");
    }
    if (this.buffer.length > NdjsonParser.MAX_BUFFER) {
      // Se descarta el parcial (fail-soft, consistente con el manejo de JSON malo).
      const dropped = this.buffer.length;
      this.buffer = "";
      out.push({
        ok: false,
        line: "",
        error: new Error(`Linea NDJSON excede ${NdjsonParser.MAX_BUFFER} bytes; parcial descartado (${dropped}).`),
      });
    }
    return out;
  }

  // Descarta cualquier linea parcial pendiente (al reiniciar el sidecar).
  reset(): void {
    this.buffer = "";
    this.features = {};
  }
}

function normalizeLine(rawLine: string): string {
  let line = rawLine;
  // CRLF de Windows: quita el retorno de carro final.
  if (line.endsWith("\r")) {
    line = line.slice(0, -1);
  }
  if (line.startsWith(BOM)) {
    line = line.slice(BOM.length);
  }
  return line.trim();
}

function parseLine(line: string, turnOutcomeEnabled = false, approvalsEnabled = false, turnDetailsEnabled = false, graphEnabled = false, responseModesEnabled = false, cloudPolicyEnabled = false, routingEnabled = false, reviewEnabled = false, missionsViewEnabled = false, memoryViewEnabled = false, observabilityViewEnabled = false, libraryViewEnabled = false, diagnosticsViewEnabled = false, historyViewEnabled = false, missionCatalogEnabled = false, diagnosticsActionsEnabled = false, libraryActionsEnabled = false, missionExtrasEnabled = false, processOutputEnabled = false, isolationEnabled = false, modelManagementEnabled = false, memoryActionsEnabled = false, missionControlsEnabled = false, approvalControlsEnabled = false, releaseChannelEnabled = false): ParsedLine {
  if (line.length > NdjsonParser.MAX_BUFFER) {
    return { ok: false, line: "", error: new Error(`Linea NDJSON excede ${NdjsonParser.MAX_BUFFER} bytes.`) };
  }
  let value: unknown;
  try {
    value = JSON.parse(line);
  } catch (error) {
    return {
      ok: false,
      line,
      error: error instanceof Error ? error : new Error(String(error)),
    };
  }
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return { ok: false, line, error: new Error("La linea NDJSON no es un objeto JSON") };
  }
  const event = normalizeBridgeEvent(value, turnOutcomeEnabled, approvalsEnabled, turnDetailsEnabled, graphEnabled, responseModesEnabled, cloudPolicyEnabled, routingEnabled, reviewEnabled, missionsViewEnabled, memoryViewEnabled, observabilityViewEnabled, libraryViewEnabled, diagnosticsViewEnabled, historyViewEnabled, missionCatalogEnabled, diagnosticsActionsEnabled, libraryActionsEnabled, missionExtrasEnabled, processOutputEnabled, isolationEnabled, modelManagementEnabled, memoryActionsEnabled, missionControlsEnabled, approvalControlsEnabled, releaseChannelEnabled);
  return event === null
    ? { ok: false, line, error: new Error(`Evento NDJSON invalido para ${CONTRACT_NAME} ${PROTOCOL_VERSION}`) }
    : { ok: true, event };
}

const EVENT_TYPES = new Set<EventType>(EVENT_TYPE_LIST);
const CONVERSATION_EVENTS = new Set<EventType>([
  "busy", "turn.start", "phase", "draft.reset", "token", "approval", "message", "turn.end", "turn.outcome", "turn.details", "approval.list.result", "approval.get.result", "approval.action.result", "status", "runtime.status", "queued_position",
  "conversation.changed", "conversation.deleted", "conversation.scope", "conversation.history", "conversation.history.page", "attachment.progress", "attachment.staged", "attachment.removed", "attachment.thumbnail.result", "attachment.opened", "attachment.revealed", "attachment.extraction.result",
  "model.catalog", "model.changed", "effort.changed", "commands.catalog", "credentials.catalog", "credential.changed", "permission.warning", "permission.change", "tool.result", "activity",
]);

export function normalizeBridgeEvent(value: unknown, turnOutcomeEnabled = false, approvalsEnabled = false, turnDetailsEnabled = false, graphEnabled = false, responseModesEnabled = false, cloudPolicyEnabled = false, routingEnabled = false, reviewEnabled = false, missionsViewEnabled = false, memoryViewEnabled = false, observabilityViewEnabled = false, libraryViewEnabled = false, diagnosticsViewEnabled = false, historyViewEnabled = false, missionCatalogEnabled = false, diagnosticsActionsEnabled = false, libraryActionsEnabled = false, missionExtrasEnabled = false, processOutputEnabled = false, isolationEnabled = false, modelManagementEnabled = false, memoryActionsEnabled = false, missionControlsEnabled = false, approvalControlsEnabled = false, releaseChannelEnabled = false): BridgeEvent | null {
  if (!isRecord(value) || typeof value.type !== "string" || !EVENT_TYPES.has(value.type as EventType)) return null;
  const type = value.type as EventType;
  if (type === "turn.routing") {
    if (!routingEnabled || !validId(value.conversation_id) || !validId(value.turn_id)) return null;
    if (!safeModelTargetIdentifier(value.requested_model_id, 512) || !safeModelTargetIdentifier(value.effective_model_id, 1025)) return null;
    if (!Array.isArray(value.fallback_chain) || value.fallback_chain.length > 64 || !value.fallback_chain.every((v) => safeModelTargetIdentifier(v, 512))) return null;
    if (!Array.isArray(value.reasons) || value.reasons.length > 8 || !value.reasons.every((v) => safeAuxiliaryText(v, 500))) return null;
    if (typeof value.cloud_used !== "boolean" || !(CLOUD_ROUTING_STATUSES as readonly unknown[]).includes(value.cloud_status)) return null;
    if (!Array.isArray(value.data_sent) || value.data_sent.length > 3 || new Set(value.data_sent).size !== value.data_sent.length || !value.data_sent.every((v) => (CLOUD_DATA_CATEGORIES as readonly unknown[]).includes(v))) return null;
    if ((!value.cloud_used && value.data_sent.length > 0) || value.cloud_used !== (value.cloud_status === "returned" || value.cloud_status === "unconfirmed")) return null;
    if ((value.pinned_mode !== null && !isTurnMode(value.pinned_mode)) || !isTurnMode(value.effective_mode)) return null;
    if (typeof value.mode_observed !== "boolean" || typeof value.truncated !== "boolean" || !nonNegativeSafeInteger(value.call_count)) return null;
    if (value.fallback_chain.length > Number(value.call_count) || (value.call_count === 0 && (value.effective_model_id !== "none" || value.cloud_status !== "none"))) return null;
    return { type, conversation_id: value.conversation_id, turn_id: value.turn_id, requested_model_id: value.requested_model_id, effective_model_id: value.effective_model_id, fallback_chain: value.fallback_chain, reasons: value.reasons, cloud_used: value.cloud_used, cloud_status: value.cloud_status as CloudRoutingStatus, pinned_mode: value.pinned_mode as import("../shared/protocol").TurnMode | null, effective_mode: value.effective_mode as import("../shared/protocol").TurnMode, mode_observed: value.mode_observed, data_sent: value.data_sent as CloudDataCategory[], call_count: Number(value.call_count), truncated: value.truncated };
  }
  if (type === "approval.action.result") {
    if (!approvalControlsEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isApprovalActionResult(value.result)) return null;
    const r = value.result;
    const details = sanitizeProtocolRecord(r.details);
    // Un hash SHA-256 es evidencia del payload autorizado, no una credencial.
    if (typeof r.details.payload_digest === "string" && /^[a-f0-9]{64}$/u.test(r.details.payload_digest)) details.payload_digest = r.details.payload_digest;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: { status: r.status, target_conversation_id: r.target_conversation_id, approval_id: r.approval_id, confirmation_token: r.confirmation_token, expires_at: r.expires_at, details } };
  }
  if (type === "mission.resume.result" || type === "mission.cancel.result") {
    if (!missionControlsEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || typeof value.mission_id !== "string" || !/^mission_[a-f0-9]{12}$/u.test(value.mission_id) || typeof value.job_id !== "string" || !/^job_[a-f0-9]{12}$/u.test(value.job_id) || typeof value.status !== "string" || !(type === "mission.cancel.result" ? ["cancelled", "cancel_requested"] : ["queued", "planning", "running", "validating", "repairing"]).includes(value.status)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), mission_id: value.mission_id, job_id: value.job_id, status: value.status };
  }
  if (type === "memory.action.result") {
    if (!memoryActionsEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isMemoryActionResult(value.result)) return null;
    const r = value.result;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: { operation: r.operation, status: r.status, summary: r.summary, approval_id: r.approval_id, confirmation_token: r.confirmation_token, expires_at: r.expires_at, patterns: r.patterns.map((p) => ({ id: p.id, kind: p.kind, module: p.module, summary: p.summary })) } };
  }
  if (type === "model.action.result") {
    if (!modelManagementEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isModelActionResult(value.result)) return null;
    const r = value.result;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: { operation: r.operation, status: r.status, summary: r.summary, approval_id: r.approval_id, confirmation_token: r.confirmation_token, expires_at: r.expires_at, details: sanitizeProtocolRecord(r.details) } };
  }
  if (type === "release.channel.result") {
    if (!releaseChannelEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isReleaseChannelResult(value.result)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: pickReleaseChannelResult(value.result) };
  }
  if (type === "library.action.result") {
    if (!libraryActionsEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isLibraryActionResult(value.result)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: pickLibraryActionResult(value.result) };
  }
  if (type === "diagnostics.action.result") {
    if (!diagnosticsActionsEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id)) || !isDiagnosticsActionResult(value.result)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: pickDiagnosticsActionResult(value.result) };
  }
  if (type === "library.snapshot" || type === "diagnostics.snapshot" || type === "diagnostics.progress" || type === "diagnostics.report") {
    const enabled = type === "library.snapshot" ? libraryViewEnabled : diagnosticsViewEnabled;
    if (!enabled || !validId(value.conversation_id)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    const base = { conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}) };
    if (type === "library.snapshot") return isLibraryView(value.library) ? { type, ...base, library: pickLibraryView(value.library) } : null;
    if (type === "diagnostics.snapshot") return isDiagnosticsView(value.diagnostics) ? { type, ...base, diagnostics: pickDiagnosticsView(value.diagnostics) } : null;
    if (type === "diagnostics.progress") return isDiagnosticsCheck(value.check) ? { type, ...base, check: pickDiagnosticsCheck(value.check) } : null;
    return isDiagnosticsReport(value.report) ? { type, ...base, report: pickDiagnosticsReport(value.report) } : null;
  }
  if (type === "memory.snapshot") {
    if (!memoryViewEnabled || !validId(value.conversation_id) || !isMemoryView(value.memory)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), memory: pickMemoryView(value.memory) };
  }
  if (type === "observability.snapshot") {
    if (!observabilityViewEnabled || !validId(value.conversation_id) || !isObservabilityView(value.observability)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), observability: pickObservabilityView(value.observability) };
  }
  if (type === "proc.stream.status") {
    if (!processOutputEnabled || !validId(value.conversation_id) || !validRequestId(value.id) || typeof value.stream_id !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(value.stream_id) || typeof value.active !== "boolean") return null;
    return { type, id: value.id as string | number, conversation_id: value.conversation_id, stream_id: value.stream_id, active: value.active };
  }
  if (type === "proc.output") {
    if (!processOutputEnabled || !validId(value.conversation_id) || typeof value.stream_id !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(value.stream_id) || !validId(value.proc_id)
      || !Number.isSafeInteger(value.sequence) || Number(value.sequence) < 1 || !Number.isSafeInteger(value.dropped) || Number(value.dropped) < 0
      || !Array.isArray(value.lines) || value.lines.length > 32 || !value.lines.every((line: unknown) => typeof line === "string" && line.length <= 1000)
      || (value.lines as string[]).reduce((n, line) => n + line.length, 0) > 4096
      || typeof value.state !== "string" || !["running", "exited", "failed", "cancelled", "unknown"].includes(value.state)
      || (value.exit_code !== null && !Number.isSafeInteger(value.exit_code))) return null;
    return { type, conversation_id: value.conversation_id, stream_id: value.stream_id, proc_id: value.proc_id, sequence: Number(value.sequence),
      lines: [...value.lines] as string[], dropped: Number(value.dropped), state: value.state as import("../shared/missionExtrasProtocol").ProcessRow["state"], exit_code: value.exit_code as number | null };
  }
  if (type === "mission.extras.snapshot") {
    if (!missionExtrasEnabled || !validId(value.conversation_id) || !validRequestId(value.id) || !isMissionExtrasSnapshot(value.extras)) return null;
    return { type, conversation_id: value.conversation_id, id: value.id as string | number, extras: pickMissionExtrasSnapshot(value.extras) };
  }
  if (type === "mission.catalog" || type === "mission.report") {
    if (!missionCatalogEnabled || !validId(value.conversation_id) || (value.id != null && !validRequestId(value.id))) return null;
    const base = { conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}) };
    if (type === "mission.catalog") return isMissionCatalog(value.catalog) ? { type, ...base, catalog: pickMissionCatalog(value.catalog) } : null;
    return isMissionReport(value.report) ? { type, ...base, report: pickMissionReport(value.report) } : null;
  }
  if (type === "mission.snapshot") {
    if (!missionsViewEnabled || !validId(value.conversation_id) || (value.mission !== null && !isMissionProjection(value.mission))) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), mission: value.mission === null ? null : pickMissionProjection(value.mission) };
  }
  if (type === "review.worktree.result") {
    if (!reviewEnabled || !validId(value.conversation_id) || !isReviewWorktreeRemoval(value.result)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    const r = value.result;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), result: { target: r.target, name: r.name, path: r.path, command: r.command, status: r.status, approval_id: r.approval_id, confirmation_token: r.confirmation_token, expires_at: r.expires_at, returncode: r.returncode, stderr: r.stderr } };
  }
  if (type === "review.snapshot") {
    if (!reviewEnabled || !validId(value.conversation_id) || !isReviewSnapshot(value.review)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), review: pickReviewSnapshot(value.review) };
  }
  if (type === "cloud.policy.changed") {
    if (!cloudPolicyEnabled || !validId(value.conversation_id) || !isProjectCloudPolicy(value.policy)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    const p = value.policy;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), policy: { project_id: p.project_id, available: p.available, enabled: p.enabled, consent_version: p.consent_version, current_consent_version: p.current_consent_version, accepted_at: p.accepted_at, updated_at: p.updated_at, requires_reconsent: p.requires_reconsent, reason: p.reason, configured: p.configured, inherits_global: p.inherits_global, ...(p.confirmation ? { confirmation: { approval_id: p.confirmation.approval_id, confirmation_token: p.confirmation.confirmation_token } } : {}) } };
  }
  if (type === "isolation.changed") {
    if (!isolationEnabled || !validId(value.conversation_id) || !isIsolationView(value.isolation)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), isolation: pickIsolationView(value.isolation) };
  }
  if (type === "mode.changed") {
    if (!responseModesEnabled || !validId(value.conversation_id) || !isTurnModeState(value.mode)) return null;
    if (value.id != null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id != null ? { id: value.id as string | number } : {}), mode: { control: value.mode.control, pinned_mode: value.mode.pinned_mode, effective_mode: value.mode.effective_mode } };
  }
  if (CONVERSATION_EVENTS.has(type) && !validId(value.conversation_id)) return null;
  if (type.startsWith("graph.")) {
    if (!graphEnabled || !validId(value.conversation_id) || !validRequestId(value.id)) return null;
    const base = { id: value.id as string | number, conversation_id: value.conversation_id as string };
    if (type === "graph.progress") return value.phase === "started" || value.phase === "completed" ? { type, ...base, phase: value.phase } : null;
    if (type === "graph.snapshot") { const snapshot = isRecord(value.snapshot) ? sanitizeGraphPayload(value.snapshot) : null; return snapshot ? { type, ...base, snapshot } : null; }
    if (type === "graph.impact.result") return isRecord(value.impact) ? { type, ...base, impact: sanitizeGraphImpact(value.impact) } : null;
    if (type === "graph.subgraph.result") { const subgraph = isRecord(value.subgraph) ? sanitizeGraphPayload(value.subgraph) : null; return subgraph ? { type, ...base, subgraph } : null; }
    if (type === "graph.answer") return isRecord(value.answer) ? { type, ...base, answer: sanitizeGraphAnswer(value.answer) } : null;
    return null;
  }
  if (type === "turn.outcome" && !turnOutcomeEnabled) return null;
  if (type === "turn.details") {
    if (!turnDetailsEnabled || !validId(value.turn_id) || !isRecord(value.details)) return null;
    const d = value.details;
    for (const key of ["context_used_tokens", "context_limit_tokens"]) {
      if (d[key] !== undefined && d[key] !== null && !(Number.isSafeInteger(d[key]) && Number(d[key]) >= 0 && Number(d[key]) <= 1_000_000_000)) return null;
    }
    const strings = (items: unknown): items is string[] => Array.isArray(items) && items.length <= 100 && items.every((item) => safeAuxiliaryText(item, 1000));
    const nullableText = (item: unknown): boolean => item === null || safeAuxiliaryText(item, 1000);
    const ids = ["turn", "context", "model", "prepass", "security", "changes", "validation", "memory", "evidence"];
    if (!(d.mission_mode === null || isMissionMode(d.mission_mode)) || !strings(d.context_paths) || !strings(d.changed_paths) || !nullableText(d.risk_class) || !nullableText(d.risk_reason) || !(d.patch_id === null || validId(d.patch_id)) || typeof d.rollback_available !== "boolean" || (d.rollback_available && d.patch_id === null) || !Array.isArray(d.layers) || d.layers.length > 9) return null;
    // Un code desconocido (sidecar mas nuevo, misma feature v1) no invalida el evento: se descarta y queda `summary`.
    const knownCode = isTurnLayerCode;
    if (!d.layers.every((layer) => isRecord(layer) && typeof layer.id === "string" && ids.includes(layer.id) && safeAuxiliaryText(layer.summary, 1000) && strings(layer.facts)
      && (layer.code === undefined || typeof layer.code === "string")
      && (layer.count === undefined || (Number.isSafeInteger(layer.count) && Number(layer.count) >= 0 && Number(layer.count) <= 1_000_000_000)))) return null;
    if (new Set(d.layers.map((layer) => (layer as Record<string, unknown>).id)).size !== d.layers.length) return null;
    if (!(d.diff === null || safeAuxiliaryText(d.diff, 20000))) return null;
    return { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, details: {
      mission_mode: d.mission_mode as import("../shared/protocol").MissionMode | null,
      ...(d.context_used_tokens !== undefined ? { context_used_tokens: d.context_used_tokens as number | null } : {}),
      ...(d.context_limit_tokens !== undefined ? { context_limit_tokens: d.context_limit_tokens as number | null } : {}),
      context_paths: d.context_paths, changed_paths: d.changed_paths, risk_class: d.risk_class as string | null,
      risk_reason: d.risk_reason as string | null, patch_id: d.patch_id as string | null, rollback_available: d.rollback_available,
      diff: d.diff as string | null,
      layers: d.layers.map((layer) => ({ id: layer.id, summary: layer.summary, ...(knownCode(layer.code) ? { code: layer.code } : {}), ...(layer.count !== undefined ? { count: layer.count } : {}), facts: [...layer.facts] })) as import("../shared/protocol").TurnLayer[],
    } };
  }
  if ((type === "approval.list.result" || type === "approval.get.result") && !approvalsEnabled) return null;
  if ((type === "turn.start" || type === "phase" || type === "draft.reset" || type === "token" || type === "approval" || type === "message" || type === "turn.end" || type === "turn.outcome") && !validId(value.turn_id)) return null;
  if (type === "ready") {
    if (value.contract !== CONTRACT_NAME || (value.protocol !== PROTOCOL_VERSION && value.protocol !== "0.5.0") || !validReadyCapabilities(value.capabilities, value.protocol)) return null;
    const sourceFeatures = isRecord(value.capabilities) && isRecord(value.capabilities.features) ? value.capabilities.features as Record<string, number> : {};
    const features = Object.freeze({ ...sourceFeatures });
    return { type, contract: CONTRACT_NAME, protocol: value.protocol, capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...CORE_EVENT_TYPES] }, features } };
  }
  if (type === "turn.start") return { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string };
  if (type === "token") return typeof value.text === "string" && nonNegativeInteger(value.draft_seq) ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, draft_seq: Number(value.draft_seq), text: value.text } : null;
  if (type === "draft.reset") return nonNegativeInteger(value.draft_seq) ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, draft_seq: Number(value.draft_seq) } : null;
  if (type === "phase") return safeAuxiliaryText(value.stage, 128) && safeAuxiliaryText(value.message, 20_000) && nonNegativeInteger(value.iteration) ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, stage: value.stage, message: value.message, iteration: Number(value.iteration) } : null;
  if (type === "message") return typeof value.text === "string" ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, text: value.text } : null;
  if (type === "error") {
    if (!safeAuxiliaryText(value.message, 20_000)) return null;
    if (value.id !== undefined && value.id !== null && !validRequestId(value.id)) return null;
    if (value.conversation_id !== undefined && !validId(value.conversation_id)) return null;
    if (value.operation_id !== undefined && !validId(value.operation_id)) return null;
    if (value.turn_id !== undefined && !validId(value.turn_id)) return null;
    if (value.code !== undefined && !safeAuxiliaryText(value.code, 128)) return null;
    return {
      type,
      message: value.message,
      ...(value.id !== undefined && value.id !== null ? { id: value.id as string | number } : {}),
      ...(typeof value.conversation_id === "string" ? { conversation_id: value.conversation_id } : {}),
      ...(typeof value.operation_id === "string" ? { operation_id: value.operation_id } : {}),
      ...(typeof value.turn_id === "string" ? { turn_id: value.turn_id } : {}),
      ...(typeof value.code === "string" ? { code: value.code } : {}),
    };
  }
  if (type === "log") return safeAuxiliaryText(value.level, 32) && safeAuxiliaryText(value.message, 20_000) ? { type, level: value.level, message: value.message } : null;
  if (type === "status") return isRecord(value.snapshot) ? { type, conversation_id: value.conversation_id as string, snapshot: sanitizeProtocolRecord(value.snapshot) } : null;
  if (type === "runtime.status") {
    if (!isRuntimeStatus(value.status) || (value.operation_id !== undefined && !validId(value.operation_id)) || (value.turn_id !== undefined && !validId(value.turn_id)) || (value.recovery !== undefined && typeof value.recovery !== "boolean")) return null;
    return { type, conversation_id: value.conversation_id as string, status: value.status, ...(typeof value.operation_id === "string" ? { operation_id: value.operation_id } : {}), ...(typeof value.turn_id === "string" ? { turn_id: value.turn_id } : {}), ...(value.recovery === true ? { recovery: true } : {}) };
  }
  if (type === "queued_position") {
    if (!validId(value.operation_id) || !Number.isInteger(value.position) || Number(value.position) < 1) return null;
    return { type, conversation_id: value.conversation_id as string, operation_id: value.operation_id, position: Number(value.position) };
  }
  if (type === "conversation.catalog") {
    if (!Array.isArray(value.conversations) || (value.active_conversation_id !== null && !validId(value.active_conversation_id))) return null;
    const conversations = value.conversations.map(normalizeSummary); if (conversations.some((item) => item === null)) return null;
    return { type, conversations: conversations as ConversationSummary[], active_conversation_id: value.active_conversation_id as string | null };
  }
  if (type === "conversation.changed") {
    const conversation = normalizeSummary(value.conversation); if (!conversation || typeof value.change !== "string") return null;
    return conversation.conversation_id === value.conversation_id ? { type, conversation_id: value.conversation_id as string, conversation, change: value.change } : null;
  }
  if (type === "conversation.deleted") return value.deleted_conversation_id === value.conversation_id ? { type, conversation_id: value.conversation_id as string, deleted_conversation_id: value.deleted_conversation_id as string } : null;
  if (type === "attachment.progress") {
    if (!validId(value.operation_id)) return null;
    if (!validRequestId(value.id)) return null;
    const progress = normalizeAttachmentProgress(value.progress);
    return progress ? { type, id: value.id as string | number, conversation_id: value.conversation_id as string, operation_id: value.operation_id, progress } : null;
  }
  if (type === "attachment.staged") {
    if (!validId(value.operation_id)) return null;
    if (!validRequestId(value.id)) return null;
    if (!Array.isArray(value.attachments)) return null; const attachments = value.attachments.map(normalizeAttachmentRef);
    if (attachments.some((item) => !item || item.conversation_id !== value.conversation_id)) return null;
    return { type, id: value.id as string | number, conversation_id: value.conversation_id as string, operation_id: value.operation_id, attachments: attachments as AttachmentRef[] };
  }
  if (type === "attachment.removed" || type === "attachment.opened" || type === "attachment.revealed") return validRequestId(value.id) && validId(value.attachment_id) ? { type, id: value.id, conversation_id: value.conversation_id as string, attachment_id: value.attachment_id } : null;
  if (type === "attachment.extraction.result") {
    if (!validRequestId(value.id) || !validId(value.attachment_id) || !isRecord(value.extraction)) return null;
    const extraction = normalizeExtraction(value.extraction);
    return extraction ? { type, id: value.id, conversation_id: value.conversation_id as string, attachment_id: value.attachment_id, extraction } : null;
  }
  if (type === "attachment.thumbnail.result") {
    if (!validRequestId(value.id) || !validId(value.attachment_id) || !isRecord(value.thumbnail)) return null;
    const thumbnail = value.thumbnail;
    if (typeof thumbnail.mime_type !== "string" || !thumbnail.mime_type.startsWith("image/") || typeof thumbnail.data_base64 !== "string" || thumbnail.data_base64.length > 350_000 || !/^[A-Za-z0-9+/]*={0,2}$/u.test(thumbnail.data_base64)) return null;
    if (thumbnail.width !== undefined && !positiveBoundedInteger(thumbnail.width, 16_384)) return null;
    if (thumbnail.height !== undefined && !positiveBoundedInteger(thumbnail.height, 16_384)) return null;
    const decodedBytes = Math.floor(thumbnail.data_base64.length * 3 / 4) - (thumbnail.data_base64.endsWith("==") ? 2 : thumbnail.data_base64.endsWith("=") ? 1 : 0);
    if (decodedBytes > 256 * 1024) return null;
    return { type, id: value.id, conversation_id: value.conversation_id as string, attachment_id: value.attachment_id, thumbnail: { mime_type: thumbnail.mime_type, data_base64: thumbnail.data_base64, ...(typeof thumbnail.width === "number" ? { width: thumbnail.width } : {}), ...(typeof thumbnail.height === "number" ? { height: thumbnail.height } : {}) } };
  }
  if (type === "model.catalog") {
    if (!Array.isArray(value.models)) return null;
    const models = value.models.map(normalizeModel);
    if (models.some((item) => item === null)) return null;
    return { type, conversation_id: value.conversation_id as string, models: models as ModelTarget[] };
  }
  if (type === "model.changed") {
    const model = normalizeModel(value.model);
    return model ? { type, conversation_id: value.conversation_id as string, model } : null;
  }
  if (type === "effort.changed") return isReasoningEffort(value.effort) ? { type, conversation_id: value.conversation_id as string, effort: value.effort } : null;
  if (type === "commands.catalog") {
    if (!Array.isArray(value.commands)) return null;
    const commands = value.commands.map(normalizeCommand);
    if (commands.some((item) => item === null)) return null;
    return { type, conversation_id: value.conversation_id as string, commands: commands as PublicCommandDescriptor[] };
  }
  if (type === "credentials.catalog") {
    if (!Array.isArray(value.credentials)) return null;
    const credentials = value.credentials.map(normalizeCredentialDescriptor);
    if (credentials.some((item) => item === null)) return null;
    return { type, conversation_id: value.conversation_id as string, credentials: credentials as CredentialDescriptor[] };
  }
  if (type === "credential.changed") {
    return validCredentialName(value.credential_name) && (value.action === "saved" || value.action === "deleted")
      ? { type, conversation_id: value.conversation_id as string, credential_name: value.credential_name, action: value.action }
      : null;
  }
  if (type === "conversation.history.page") {
    if (!historyViewEnabled || !validId(value.conversation_id) || !validHistoryMessages(value.messages, value.conversation_id as string)
      || !Array.isArray(value.messages) || value.messages.length > 50 || typeof value.generation !== "string" || !/^[a-f0-9]{32}$/.test(value.generation)
      || !Number.isSafeInteger(value.total) || Number(value.total) < value.messages.length || Number(value.total) > 10000 || typeof value.reset !== "boolean"
      || (value.id !== undefined && !validRequestId(value.id)) || Buffer.byteLength(JSON.stringify(value), "utf8") > 512 * 1024) return null;
    const cursorPattern = new RegExp(`^${value.generation}:[1-9][0-9]{0,15}$`);
    if (value.next_before !== null && (typeof value.next_before !== "string" || !cursorPattern.test(value.next_before))) return null;
    const rows = value.messages as Array<Record<string, unknown>>;
    if (!rows.every((item) => typeof item.id === "string" && cursorPattern.test(item.id) && (item.content as string).length <= 8021)) return null;
    const sequences = rows.map((item) => Number((item.id as string).split(":")[1]));
    if (sequences.some((seq, index) => index > 0 && seq <= sequences[index - 1]) || (value.next_before !== null && (rows.length === 0 || value.next_before !== rows[0].id))) return null;
    return { type, conversation_id: value.conversation_id, ...(value.id !== undefined ? { id: value.id as string | number } : {}), generation: value.generation, total: Number(value.total), next_before: value.next_before as string | null, reset: value.reset, messages: rows.map(normalizeHistoryRow) };
  }
  if (type === "conversation.history") {
    if (!validHistoryMessages(value.messages, value.conversation_id as string)) return null;
    return { type, conversation_id: value.conversation_id as string, messages: (value.messages as Array<Record<string, unknown>>).map((item) => ({ role: item.role as "user" | "assistant", content: item.content as string, ...(Array.isArray(item.attachment_refs) ? { attachment_refs: item.attachment_refs.map(normalizeAttachmentRef) as AttachmentRef[] } : {}) })) };
  }
  if (type === "conversation.scope") {
    const scope = normalizeConversationScope(value.scope, value.conversation_id as string);
    return scope ? { type, conversation_id: value.conversation_id as string, scope } : null;
  }
  if (type === "approval") return normalizeApproval(value);
  if (type === "turn.end") return value.status === "ok" || value.status === "error" || value.status === "awaiting_approval" || value.status === "cancelled" ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, status: value.status } : null;
  if (type === "approval.list.result" || type === "approval.get.result") {
    const base = { conversation_id: value.conversation_id as string, ...(value.id !== undefined && value.id !== null && validRequestId(value.id) ? { id: value.id as string | number } : {}) };
    if (type === "approval.get.result") {
      if (value.item === null) return { type, ...base, item: null };
      const item = normalizeApprovalItem(value.item);
      return item ? { type, ...base, item } : null;
    }
    if (!Array.isArray(value.items) || value.items.length > 500) return null;
    const items = value.items.map(normalizeApprovalItem);
    return items.every((item) => item !== null) ? { type, ...base, items: items as ApprovalItem[] } : null;
  }
  if (type === "turn.outcome") {
    return isTurnOutcome(value.outcome) && isRecoveryActions(value.recovery_actions)
      ? { type, conversation_id: value.conversation_id as string, turn_id: value.turn_id as string, outcome: value.outcome, recovery_actions: value.recovery_actions }
      : null;
  }
  if (type === "tool.result") {
    if (!safeAuxiliaryText(value.name, 128) || !isRecord(value.result) || (value.id !== undefined && value.id !== null && !validRequestId(value.id)) || (value.turn_id !== undefined && !validId(value.turn_id))) return null;
    return { type, conversation_id: value.conversation_id as string, name: value.name, result: normalizeToolResultRecord(value.name, value.result), ...(value.id !== undefined && value.id !== null ? { id: value.id as string | number } : {}), ...(typeof value.turn_id === "string" ? { turn_id: value.turn_id } : {}) };
  }
  if (type === "activity") return safeAuxiliaryText(value.kind, 128) && isRecord(value.payload) ? { type, conversation_id: value.conversation_id as string, kind: value.kind, payload: normalizeActivityPayload(value.kind, value.payload) } : null;
  if (type === "permission.warning") return isPermissionMode(value.mode) && safeAuxiliaryText(value.warning, 20_000) ? { type, conversation_id: value.conversation_id as string, mode: value.mode, warning: value.warning } : null;
  if (type === "permission.change") {
    if (!isPermissionMode(value.mode) || (value.status !== "applied" && value.status !== "requires_decision" && value.status !== "pending_next_turn")) return null;
    if (value.choices !== undefined && (!Array.isArray(value.choices) || value.choices.some((item) => item !== "interrupt_now" && item !== "next_turn") || new Set(value.choices).size !== value.choices.length)) return null;
    return { type, conversation_id: value.conversation_id as string, mode: value.mode, status: value.status, ...(Array.isArray(value.choices) ? { choices: value.choices as Array<"interrupt_now" | "next_turn"> } : {}) };
  }
  if (type === "parallelism.changed") return Number.isInteger(value.parallelism) && Number(value.parallelism) >= 1 && Number(value.parallelism) <= 8 ? { type, parallelism: Number(value.parallelism) } : null;
  if (type === "busy") {
    if (value.id !== undefined && value.id !== null && !validRequestId(value.id)) return null;
    return { type, conversation_id: value.conversation_id as string, ...(value.id !== undefined && value.id !== null ? { id: value.id as string | number } : {}) };
  }
  if (type === "ack") {
    if (value.id !== undefined && value.id !== null && !validRequestId(value.id)) return null;
    if (value.conversation_id !== undefined && !validId(value.conversation_id)) return null;
    if (value.operation_id !== undefined && !validId(value.operation_id)) return null;
    return { type, ...(value.id !== undefined && value.id !== null ? { id: value.id as string | number } : {}), ...(typeof value.conversation_id === "string" ? { conversation_id: value.conversation_id } : {}), ...(typeof value.operation_id === "string" ? { operation_id: value.operation_id } : {}) };
  }
  return null;
}

function normalizeSummary(value: unknown): ConversationSummary | null {
  if (!isRecord(value) || !validId(value.conversation_id) || typeof value.title !== "string" || (value.project_id !== null && !validId(value.project_id)) || (value.primary_working_directory !== null && typeof value.primary_working_directory !== "string") || !isPermissionMode(value.permission_mode) || !isReasoningEffort(value.reasoning_effort) || !validId(value.model_target_id) || !isRuntimeStatus(value.runtime_status) || (value.queued_position !== null && (!Number.isInteger(value.queued_position) || Number(value.queued_position) < 1)) || typeof value.created_at !== "string" || typeof value.updated_at !== "string" || (value.archived_at !== null && typeof value.archived_at !== "string")) return null;
  return { conversation_id: value.conversation_id, title: value.title, project_id: value.project_id, primary_working_directory: value.primary_working_directory, permission_mode: value.permission_mode, reasoning_effort: value.reasoning_effort, model_target_id: value.model_target_id, runtime_status: value.runtime_status, queued_position: value.queued_position as number | null, created_at: value.created_at, updated_at: value.updated_at, archived_at: value.archived_at };
}

function normalizeModel(value: unknown): ModelTarget | null {
  if (!isRecord(value) || !validModelTargetId(value.target_id) || typeof value.provider !== "string" || typeof value.model !== "string" || typeof value.display_name !== "string" || (value.origin !== "configured" && value.origin !== "discovered") || (value.scope !== "local" && value.scope !== "cloud") || typeof value.ready !== "boolean" || (value.blocker !== undefined && value.blocker !== null && typeof value.blocker !== "string") || !Array.isArray(value.capabilities) || value.capabilities.some((item) => typeof item !== "string")) return null;
  return { target_id: value.target_id, provider: value.provider, model: value.model, display_name: value.display_name, origin: value.origin, scope: value.scope, ready: value.ready, ...(value.blocker !== undefined ? { blocker: value.blocker as string | null } : {}), capabilities: value.capabilities as string[] };
}

function normalizeCommand(value: unknown): PublicCommandDescriptor | null {
  if (!isRecord(value) || typeof value.name !== "string" || typeof value.description !== "string" || typeof value.usage !== "string" || !Array.isArray(value.arguments) || value.arguments.some((item) => typeof item !== "string") || !Array.isArray(value.keywords) || value.keywords.some((item) => typeof item !== "string") || typeof value.available !== "boolean") return null;
  return { name: value.name, description: value.description, usage: value.usage, arguments: value.arguments as string[], keywords: value.keywords as string[], available: value.available };
}

function normalizeCredentialDescriptor(value: unknown): CredentialDescriptor | null {
  if (!isRecord(value) || !validCredentialName(value.name) || typeof value.hint !== "string" || typeof value.updated_at !== "string" || !Array.isArray(value.profiles) || value.profiles.some((profile) => !safeProviderLabel(profile))) return null;
  if (value.source === "environment") {
    return value.storage === "environment" && value.hint === "Definida por el entorno"
      ? { name: value.name, hint: value.hint, storage: "environment", source: "environment", updated_at: value.updated_at, profiles: value.profiles as string[] }
      : null;
  }
  if (value.source === "missing") {
    return value.storage === "" && value.hint === "Sin configurar"
      ? { name: value.name, hint: value.hint, storage: "", source: "missing", updated_at: value.updated_at, profiles: value.profiles as string[] }
      : null;
  }
  if (value.source !== "store" || (value.storage !== "dpapi" && value.storage !== "keyring" && value.storage !== "file") || !safeCredentialHint(value.hint)) return null;
  return { name: value.name, hint: value.hint, storage: value.storage, source: "store", updated_at: value.updated_at, profiles: value.profiles as string[] };
}

function validCredentialName(value: unknown): value is string {
  return typeof value === "string" && /^[A-Z][A-Z0-9_]{2,63}$/u.test(value);
}

function safeCredentialHint(value: string): boolean {
  return value === "" || value === "****";
}

function safeProviderLabel(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 120 && !/[\\/\u0000-\u001f]/u.test(value);
}

export function normalizeAttachmentRef(value: unknown): AttachmentRef | null {
  if (!isRecord(value) || !validId(value.attachment_id) || !validId(value.conversation_id) || !safeDisplayName(value.display_name) || !validMimeType(value.mime_type) || !nonNegativeSafeInteger(value.size_bytes) || typeof value.sha256 !== "string" || !/^[A-Fa-f0-9]{64}$/u.test(value.sha256) || (value.source !== "picker" && value.source !== "drop" && value.source !== "clipboard") || !validExtractionStatus(value.extraction_status) || !validCreatedAt(value.created_at)) return null;
  return {
    attachment_id: value.attachment_id,
    conversation_id: value.conversation_id,
    display_name: value.display_name,
    mime_type: value.mime_type,
    size_bytes: value.size_bytes as number,
    sha256: value.sha256,
    source: value.source,
    extraction_status: value.extraction_status,
    created_at: value.created_at,
  };
}
function normalizeAttachmentProgress(value: unknown): AttachmentProgress | null {
  if (!isRecord(value) || !nonNegativeInteger(value.item_index) || !positiveBoundedInteger(value.item_count, 64) || Number(value.item_index) >= Number(value.item_count)) return null;
  if (value.completed_bytes !== undefined && !nonNegativeSafeInteger(value.completed_bytes)) return null;
  if (value.total_bytes !== undefined && !nonNegativeSafeInteger(value.total_bytes)) return null;
  if (value.status !== undefined && value.status !== "copying" && value.status !== "extracting" && value.status !== "completed" && value.status !== "rolling_back") return null;
  let name: string | undefined;
  if (value.name !== undefined) {
    if (typeof value.name !== "string") return null;
    name = value.name.split(/[\\/]/u).at(-1)?.replace(/[\u0000-\u001f\u007f]/gu, "").slice(0, 255);
    if (!name) return null;
  }
  return {
    item_index: Number(value.item_index),
    item_count: Number(value.item_count),
    ...(name ? { name } : {}),
    ...(value.completed_bytes !== undefined ? { completed_bytes: Number(value.completed_bytes) } : {}),
    ...(value.total_bytes !== undefined ? { total_bytes: Number(value.total_bytes) } : {}),
    ...(value.status !== undefined ? { status: value.status } : {}),
  };
}
const FORBIDDEN_OBJECT_KEYS = new Set(["__proto__", "prototype", "constructor"]);
const TOOL_RESULT_FIELDS = new Set(["status", "output", "artifacts", "requires_approval", "blocked_reason", "approval_id", "confirmation_policy", "confirm_strict"]);
const ACTIVITY_FIELDS = new Set(["status", "artifacts", "blocked_reason", "job_id", "operation_id", "search_id", "cancelled", "category", "result", "created_at"]);

function normalizeConversationScope(value: unknown, conversationId: string): Record<string, unknown> | null {
  if (!isRecord(value)) return null;
  if (value.conversation_id !== undefined && value.conversation_id !== conversationId) return null;
  const safe: Record<string, unknown> = {};
  if (value.schema !== undefined) { if (!safeAuxiliaryText(value.schema, 100)) return null; safe.schema = value.schema; }
  if (value.schema_version !== undefined) { if (!nonNegativeSafeInteger(value.schema_version)) return null; safe.schema_version = value.schema_version; }
  if (value.conversation_id === conversationId) safe.conversation_id = conversationId;
  if (value.project_id !== undefined) { if (value.project_id !== null && !validId(value.project_id)) return null; safe.project_id = value.project_id; }
  for (const key of ["scratch_directory", "primary_working_directory"] as const) {
    const item = value[key];
    if (item === null) safe[key] = null;
    else if (safeContractPath(item)) safe[key] = item;
    else if (item !== undefined) return null;
  }
  if (value.additional_working_directories !== undefined) {
    if (!Array.isArray(value.additional_working_directories) || value.additional_working_directories.length > 64 || value.additional_working_directories.some((item) => !safeContractPath(item))) return null;
    safe.additional_working_directories = [...value.additional_working_directories];
  }
  if (value.permission_mode !== undefined) { if (!isPermissionMode(value.permission_mode)) return null; safe.permission_mode = value.permission_mode; }
  const access = value.network_access;
  if (access === "off" || access === "docs" || access === "todo") safe.network_access = access;
  if (value.automatic_warning_accepted !== undefined) { if (typeof value.automatic_warning_accepted !== "boolean") return null; safe.automatic_warning_accepted = value.automatic_warning_accepted; }
  if (value.active_search_ids !== undefined) { if (!Array.isArray(value.active_search_ids) || value.active_search_ids.length > 64 || value.active_search_ids.some((item) => !validId(item))) return null; safe.active_search_ids = [...value.active_search_ids]; }
  if (value.interrupted_job_id !== undefined) { if (value.interrupted_job_id !== null && !validId(value.interrupted_job_id)) return null; safe.interrupted_job_id = value.interrupted_job_id; }
  if (value.working_directories !== undefined) {
    if (!Array.isArray(value.working_directories) || value.working_directories.length > 64) return null;
    const directories = value.working_directories.map((item) => isRecord(item) && safeContractPath(item.path) && safeAuxiliaryText(item.role, 64) && typeof item.available === "boolean" ? { path: item.path, role: item.role, available: item.available } : null);
    if (directories.some((item) => item === null)) return null;
    safe.working_directories = directories;
  }
  return safe;
}

function normalizeToolResultRecord(name: string, value: Record<string, unknown>): Record<string, unknown> {
  const safe = sanitizeProtocolRecord(value, TOOL_RESULT_FIELDS);
  if (isRecord(value.args)) {
    safe.args = sanitizeProtocolRecord(value.args);
    // Rutas del contexto del agente ya confinado; no se admiten rutas externas.
    for (const key of ["path", "relative_path"] as const) {
      if (safeRelativePath(value.args[key])) (safe.args as Record<string, unknown>)[key] = value.args[key];
    }
  }
  if (typeof value.duration_ms === "number" && nonNegativeSafeInteger(value.duration_ms) && value.duration_ms <= 1e9) safe.duration_ms = value.duration_ms;
  if (isRecord(value.artifacts)) safe.artifacts = normalizeToolArtifacts(name, value.artifacts);
  if (safeConfirmationHint(value.confirmation_token)) safe.confirmation_token = value.confirmation_token;
  return safe;
}
function safeConfirmationHint(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 500 && !/[\u0000-\u001f\u007f-\u009f\p{Cf}]/u.test(value) && !/(?:bearer\s+\S+|(?:api[_-]?key|authorization|password|secret|credential)(?:\s+|\s*[:=])\S+)/iu.test(value);
}
function normalizeToolArtifacts(name: string, value: Record<string, unknown>): Record<string, unknown> {
  const safe = sanitizeProtocolRecord(value);
  if (name === "read_file" && safeRelativePath(value.path)) safe.path = value.path;
  if (name === "read_file" && typeof value.extractor === "string" && safeAuxiliaryText(value.extractor, 64)) safe.extractor = value.extractor;
  if (name === "search_files" && Array.isArray(value.results) && value.results.length <= 256) {
    safe.results = value.results.map((item) => {
      if (!isRecord(item)) return null;
      const normalized = sanitizeProtocolRecord(item);
      if (safeRelativePath(item.path)) normalized.path = item.path;
      return normalized;
    }).filter((item) => item !== null);
  }
  return safe;
}
function normalizeActivityPayload(kind: string, value: Record<string, unknown>): Record<string, unknown> {
  const safe = sanitizeProtocolRecord(value, ACTIVITY_FIELDS);
  if (kind === "sensitive_file_read" && safeContractPath(value.path)) safe.path = value.path;
  return safe;
}
function safeContractPath(value: unknown): value is string {
  if (typeof value !== "string" || value.length < 1 || value.length > 32_768 || /[\p{Cc}\p{Cf}]/u.test(value) || value.includes("://")) return false;
  return /^[A-Za-z]:[\\/]/u.test(value) || !/^[A-Za-z][A-Za-z0-9+.-]*:/u.test(value);
}
function safeRelativePath(value: unknown): value is string {
  return safeContractPath(value) && !/^[A-Za-z]:/u.test(value) && !/^[\\/]/u.test(value) && !/(?:^|[\\/])\.\.(?:[\\/]|$)/u.test(value);
}

// ---- Payloads del grafo -------------------------------------------------------------------------------
// El saneador generico (sanitizeProtocolRecord) esta pensado para datos de TERCEROS y hace dos cosas que rompian la
// pantalla del grafo con un proyecto real (QA de NEXO-4pb.10 sobre el propio repositorio):
//  1. descarta cualquier array de mas de 256 elementos: un snapshot de 2000 nodos llegaba SIN `nodes` ni `edges`;
//  2. descarta toda clave que contenga "path": los nodos perdian `path`, el impacto `changed_paths` y las respuestas
//     `values.path`, que el renderer exige (todo el grafo terminaba en `invalid-node`/`invalid-impact`).
// En el grafo `path` es una ruta RELATIVA al proyecto, no del sistema de archivos. Aqui se aceptan SOLO esas claves y
// SOLO con una ruta relativa valida; todo lo demas sigue el saneado generico. Los arrays voluminosos llevan limites
// iguales a los topes del runtime (nexo/code_graph.py: export_snapshot, 2000 nodos y 8000 aristas) y un array por
// encima del tope invalida el evento (falla cerrado). docs/contracts/graph-wire-samples.json fija la cadena completa.
export const GRAPH_MAX_NODES = 2_000;
export const GRAPH_MAX_EDGES = 8_000;
export const GRAPH_MAX_COMMUNITIES = 2_000;
const GRAPH_BULK_LIMITS: Readonly<Record<string, number>> = { nodes: GRAPH_MAX_NODES, edges: GRAPH_MAX_EDGES, communities: GRAPH_MAX_COMMUNITIES };
const GRAPH_PATH_KEYS: ReadonlySet<string> = new Set(["path"]);
const GRAPH_CHANGED_PATHS_MAX = 20;
/** Ruta relativa a la raiz del proyecto: nunca absoluta, de unidad, con esquema, con `..` ni con caracteres de control. */
function relativeProjectPath(value: unknown): value is string {
  if (typeof value !== "string" || value.length === 0 || value.length > 1_024) return false;
  if (/[\u0000-\u001f\u007f-\u009f\p{Cf}]/u.test(value)) return false;
  if (/^[\\/~]/u.test(value) || /^[A-Za-z][A-Za-z0-9+.-]*:/u.test(value) || /(?:^|[\\/])\.\.(?:[\\/]|$)/u.test(value)) return false;
  return true;
}
/** Como sanitizeProtocolRecord, pero `pathKeys` se conservan (solo con ruta relativa valida) en lugar de descartarse. */
function sanitizeGraphRecord(value: Record<string, unknown>, pathKeys: ReadonlySet<string> = GRAPH_PATH_KEYS): Record<string, unknown> {
  const safe: Record<string, unknown> = {};
  if (Object.keys(value).length > 64) return safe;
  for (const [key, item] of Object.entries(value)) {
    if (pathKeys.has(key)) { if (relativeProjectPath(item)) safe[key] = item; continue; }
    if (unsafeProtocolKey(key) || key.length > 64) continue;
    const sanitized = sanitizeProtocolValue(item, 2);
    if (sanitized !== undefined) safe[key] = sanitized;
  }
  return safe;
}
function sanitizeGraphPayload(value: Record<string, unknown>): Record<string, unknown> | null {
  const rest: Record<string, unknown> = {};
  const lists: Record<string, Array<Record<string, unknown>>> = {};
  for (const [key, item] of Object.entries(value)) {
    const limit = Object.hasOwn(GRAPH_BULK_LIMITS, key) ? GRAPH_BULK_LIMITS[key] : undefined;
    if (limit === undefined || !Array.isArray(item)) { rest[key] = item; continue; }
    if (item.length > limit) return null;
    lists[key] = item.flatMap((entry) => (isRecord(entry) ? [sanitizeGraphRecord(entry)] : []));
  }
  return { ...sanitizeProtocolRecord(rest), ...lists };
}
/** `graph.impact.result`: {available, ready, impact: {changed_paths, direct_dependents, ...}}. */
function sanitizeGraphImpact(value: Record<string, unknown>): Record<string, unknown> {
  const { impact, ...outer } = value;
  const safe = sanitizeProtocolRecord(outer);
  if (!isRecord(impact)) return safe;
  const { changed_paths: changed, ...report } = impact;
  const inner = sanitizeProtocolRecord(report);
  if (Array.isArray(changed) && changed.length <= GRAPH_CHANGED_PATHS_MAX && changed.every(relativeProjectPath)) inner.changed_paths = [...changed];
  return { ...safe, impact: inner };
}
/** `graph.answer`: `values.path` es la ruta relativa del nodo consultado. */
function sanitizeGraphAnswer(value: Record<string, unknown>): Record<string, unknown> {
  const { values, ...rest } = value;
  const safe = sanitizeProtocolRecord(rest);
  return isRecord(values) ? { ...safe, values: sanitizeGraphRecord(values) } : safe;
}
function sanitizeProtocolRecord(value: Record<string, unknown>, allowedKeys?: ReadonlySet<string>, depth = 0): Record<string, unknown> {
  const safe: Record<string, unknown> = {};
  if (depth > 6 || Object.keys(value).length > 256) return safe;
  for (const [key, item] of Object.entries(value)) {
    if (unsafeProtocolKey(key) || key.length > 64 || (allowedKeys && !allowedKeys.has(key))) continue;
    const sanitized = sanitizeProtocolValue(item, depth + 1);
    if (sanitized !== undefined) safe[key] = sanitized;
  }
  return safe;
}
function sanitizeProtocolValue(value: unknown, depth: number): unknown | undefined {
  if (depth > 6) return undefined;
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value === "string") return safeNestedText(value) ? value : undefined;
  if (Array.isArray(value)) {
    if (value.length > 256) return undefined;
    const safe: unknown[] = [];
    for (const item of value) {
      const sanitized = sanitizeProtocolValue(item, depth + 1);
      if (sanitized !== undefined) safe.push(sanitized);
    }
    return safe;
  }
  return isRecord(value) ? sanitizeProtocolRecord(value, undefined, depth + 1) : undefined;
}
function safeNestedText(value: string): boolean {
  if (value.length > 20_000 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\p{Cf}]/u.test(value)) return false;
  if (/(?:bearer\s+\S+|(?:token|api[_-]?key|authorization|password|secret|credential)(?:\s+|\s*[:=])\S+)/iu.test(value)) return false;
  if (/(?:file:\/\/|data:)/iu.test(value) || /(?:^|\s)[A-Za-z]:[\\/]\S*/u.test(value) || /(?:^|\s)\\\\\S+/u.test(value) || /(?:^|\s)\/\S+/u.test(value) || /(?:^|[\\/])\.\.(?:[\\/]|$)/u.test(value)) return false;
  for (const match of value.matchAll(/https?:\/\/[^\s]+/giu)) {
    try { const url = new URL(match[0]); if (url.username || url.password || url.search || url.hash) return false; }
    catch { return false; }
  }
  return true;
}
function safeAuxiliaryText(value: unknown, max: number): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= max && safeNestedText(value);
}
// Proyeccion del runtime (nexo/bridge/production_services.py: extraction): campos conocidos con
// validadores propios. mime_type lleva "/" por definicion y text es contenido de documento ya
// redactado por el runtime ("clave=[REDACTED]"), que el renderer muestra como texto plano; el resto
// de claves desconocidas sigue el saneado estricto generico y todo falla cerrado.
const EXTRACTION_TEXT_MAX = 140_000;
function normalizeExtraction(value: Record<string, unknown>): Record<string, unknown> | null {
  if (Object.keys(value).length > 64) return null;
  const known: Record<string, unknown> = {};
  const rest: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (unsafeProtocolKey(key)) return null;
    // status, mime_type y size_bytes con los mismos validadores que AttachmentRef (normalizeAttachmentRef).
    if (key === "status" || key === "extractor") { if (!validExtractionStatus(item)) return null; known[key] = item; }
    else if (key === "mime_type") { if (!validMimeType(item)) return null; known[key] = item; }
    else if (key === "size_bytes") { if (!nonNegativeSafeInteger(item)) return null; known[key] = item; }
    else if (key === "degraded") { if (typeof item !== "boolean") return null; known[key] = item; }
    else if (key === "text") { if (typeof item !== "string" || !safeExtractedText(item)) return null; known[key] = item; }
    // Los motivos del extractor llevan "/" legitimo ("Pillow/OCR no disponibles"): mismo validador, acotado.
    else if (key === "degraded_reason") { if (typeof item !== "string" || item.length > 2_000 || !safeExtractedText(item)) return null; known[key] = item; }
    else if (key === "warnings") {
      if (!Array.isArray(item) || item.length > 64 || !item.every((warning) => typeof warning === "string" && warning.length <= 2_000 && safeExtractedText(warning))) return null;
      known[key] = [...item];
    }
    // Registro derivado con revision y preview integro (feature attachment_extraction_edit): validador propio.
    else if (key === "artifact") { const artifact = normalizeArtifact(item); if (!artifact) return null; known[key] = artifact; }
    else rest[key] = item;
  }
  const sanitized = sanitizeStrictProtocolRecord(rest);
  return sanitized ? { ...sanitized, ...known } : null;
}
// nexo/attachment_artifacts.py: AttachmentArtifactRecord.to_public_dict. El preview usa la misma regla que `text`
// (safeExtractedText): el bridge la aplica antes de guardar una correccion para que nunca se guarde algo que esta
// funcion descartaria (docs/contracts/attachment-correction-preview.cases.json).
const ARTIFACT_KEYS = ["phase", "depth", "extractor", "preview", "warnings", "provenance", "degraded_reason", "revision", "corrected_at"];
const ARTIFACT_PHASES = new Set(["ready", "partial", "unsupported", "failed", "canceled"]);
const ARTIFACT_DEPTHS = new Set(["semantic", "structural", "metadata", "unsupported"]);
function normalizeArtifact(value: unknown): Record<string, unknown> | null {
  if (!isRecord(value) || Object.keys(value).some((key) => !ARTIFACT_KEYS.includes(key)) || ARTIFACT_KEYS.some((key) => !(key in value))) return null;
  if (typeof value.phase !== "string" || !ARTIFACT_PHASES.has(value.phase) || typeof value.depth !== "string" || !ARTIFACT_DEPTHS.has(value.depth)) return null;
  if (!validExtractionStatus(value.extractor) || typeof value.preview !== "string" || !safeExtractedText(value.preview)) return null;
  const warnings = value.warnings;
  if (!Array.isArray(warnings) || warnings.length > 32 || !warnings.every((warning) => typeof warning === "string" && warning.length <= 2_000 && safeExtractedText(warning))) return null;
  const provenance = value.provenance;
  if (!isRecord(provenance) || Object.keys(provenance).length !== 3 || provenance.source !== "local" || !validMimeType(provenance.mime_type) || !nonNegativeSafeInteger(provenance.size_bytes)) return null;
  if (value.degraded_reason !== null && (typeof value.degraded_reason !== "string" || value.degraded_reason.length > 2_000 || !safeExtractedText(value.degraded_reason))) return null;
  if (!Number.isSafeInteger(value.revision) || Number(value.revision) < 1) return null;
  if (value.corrected_at !== null && !validCreatedAt(value.corrected_at)) return null;
  return {
    phase: value.phase, depth: value.depth, extractor: value.extractor, preview: value.preview, warnings: [...warnings],
    provenance: { source: "local", mime_type: provenance.mime_type, size_bytes: provenance.size_bytes },
    degraded_reason: value.degraded_reason, revision: value.revision, corrected_at: value.corrected_at,
  };
}
function safeExtractedText(value: string): boolean {
  if (value.length > EXTRACTION_TEXT_MAX || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\p{Cf}]/u.test(value)) return false;
  // Secretos sin redactar: el runtime deja "clave=[REDACTED]"; cualquier otro valor tras clave falla cerrado.
  if (/bearer\s+(?!\[REDACTED)\S+|(?:token|api[_-]?key|authorization|password|secret|credential)\s*[:=]\s*(?!\[REDACTED)\S+/iu.test(value)) return false;
  if (/(?:file:\/\/|data:|javascript:|vbscript:)/iu.test(value) || /(?:^|\s)[A-Za-z]:[\\/]\S*/u.test(value) || /(?:^|\s)\\\\\S+/u.test(value) || /(?:^|\s)\/\S+/u.test(value) || /(?:^|[\\/])\.\.(?:[\\/]|$)/u.test(value)) return false;
  for (const match of value.matchAll(/https?:\/\/[^\s]+/giu)) {
    try { const url = new URL(match[0]); if (url.username || url.password || url.search || url.hash) return false; }
    catch { return false; }
  }
  return true;
}
function sanitizeStrictProtocolRecord(value: Record<string, unknown>, depth = 0): Record<string, unknown> | null {
  if (depth > 6 || Object.keys(value).length > 256) return null;
  const safe: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (unsafeProtocolKey(key) || key.length > 64) return null;
    const sanitized = sanitizeStrictProtocolValue(item, depth + 1);
    if (sanitized === INVALID_PROTOCOL_VALUE) return null;
    safe[key] = sanitized;
  }
  return safe;
}
const INVALID_PROTOCOL_VALUE = Symbol("invalid-protocol-value");
function sanitizeStrictProtocolValue(value: unknown, depth: number): unknown | typeof INVALID_PROTOCOL_VALUE {
  if (depth > 6) return INVALID_PROTOCOL_VALUE;
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : INVALID_PROTOCOL_VALUE;
  if (typeof value === "string") return safeStrictNestedText(value) ? value : INVALID_PROTOCOL_VALUE;
  if (Array.isArray(value)) {
    if (value.length > 256) return INVALID_PROTOCOL_VALUE;
    const safe: unknown[] = [];
    for (const item of value) {
      const sanitized = sanitizeStrictProtocolValue(item, depth + 1);
      if (sanitized === INVALID_PROTOCOL_VALUE) return INVALID_PROTOCOL_VALUE;
      safe.push(sanitized);
    }
    return safe;
  }
  if (isRecord(value)) return sanitizeStrictProtocolRecord(value, depth + 1) ?? INVALID_PROTOCOL_VALUE;
  return INVALID_PROTOCOL_VALUE;
}
function unsafeProtocolKey(key: string): boolean {
  if (FORBIDDEN_OBJECT_KEYS.has(key) || !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/u.test(key) || /[\p{Cc}\p{Cf}]/u.test(key)) return true;
  const canonical = key.replace(/[-_]/gu, "").toLowerCase();
  return ["path", "uri", "url", "directory", "inline", "blob", "base64", "secret", "token", "apikey", "authorization", "password", "credential", "cookie"].some((marker) => canonical.includes(marker));
}
function safeStrictNestedText(value: string): boolean {
  return safeNestedText(value) && !/[\\/]/u.test(value) && !/^[A-Za-z][A-Za-z0-9+.-]*:/u.test(value);
}
function normalizeApproval(value: Record<string, unknown>): BridgeEvent | null {
  if (value.risk_level !== undefined && value.risk_level !== "low" && value.risk_level !== "medium" && value.risk_level !== "high") return null;
  if (value.risk_class !== undefined && !safeAuxiliaryText(value.risk_class, 128)) return null;
  if (value.risk_reason !== undefined && !safeAuxiliaryText(value.risk_reason, 1000)) return null;
  if (value.kind !== "patch" && value.kind !== "action" && value.kind !== "plan" && value.kind !== "cloud_fallback" && value.kind !== "provider_egress") return null;
  if (!validId(value.conversation_id) || !validId(value.turn_id) || typeof value.confirm_strict !== "boolean" || typeof value.summary !== "string") return null;
  const egress = value.egress === undefined ? undefined : normalizeCloudManifest(value.egress, value.kind);
  if (value.egress !== undefined && !egress) return null;
  if (value.confirmation_token !== undefined && !safeConfirmationHint(value.confirmation_token)) return null;
  const cloud = value.kind === "cloud_fallback" || value.kind === "provider_egress";
  if (cloud && (!validId(value.job_id) || !egress)) return null;
  if (cloud && !safeCloudSummary(value.summary)) return null;
  return { type: "approval", conversation_id: value.conversation_id, turn_id: value.turn_id, kind: value.kind, confirm_strict: value.confirm_strict, summary: value.summary,
    ...(safeConfirmationHint(value.confirmation_token) ? { confirmation_token: value.confirmation_token } : {}),
    ...(value.risk_level !== undefined ? { risk_level: value.risk_level as "low" | "medium" | "high" } : {}),
    ...(typeof value.risk_class === "string" ? { risk_class: value.risk_class } : {}),
    ...(typeof value.risk_reason === "string" ? { risk_reason: value.risk_reason } : {}),
    ...(validId(value.job_id) ? { job_id: value.job_id } : {}),
    ...(!cloud && Array.isArray(value.files) && value.files.every((item) => typeof item === "string") ? { files: value.files as string[] } : {}),
    ...(!cloud && typeof value.diff === "string" ? { diff: value.diff } : {}), ...(egress ? { egress } : {}) };
}
function normalizeCloudManifest(value: unknown, kind: "patch" | "action" | "plan" | "cloud_fallback" | "provider_egress"): import("../shared/protocol").CloudEgressManifest | null {
  if (!isRecord(value) || !safeCloudDestination(value.destination) || !safeCloudLabel(value.retention) || !safeCloudSlug(value.delivery, 64) || !safeCloudLabel(value.provider) || !safeModelId(value.model)) return null;
  if (value.request_id !== undefined && !validRequestId(value.request_id)) return null;
  if (value.attempt_id !== undefined && !validId(value.attempt_id)) return null;
  const hasAttachments = Object.prototype.hasOwnProperty.call(value, "attachments");
  const hasManifests = Object.prototype.hasOwnProperty.call(value, "manifests");
  if (kind === "provider_egress" && (!hasManifests || hasAttachments)) return null;
  if (kind === "cloud_fallback" && (!hasAttachments || hasManifests)) return null;
  if (kind !== "provider_egress" && kind !== "cloud_fallback") return null;
  const raw = hasManifests ? value.manifests : value.attachments;
  if (!Array.isArray(raw) || raw.length > MAX_ATTACHMENT_IDS || (kind === "provider_egress" && raw.length < 1)) return null;
  const destination = value.destination as string; const retention = value.retention as string; const delivery = value.delivery as string;
  const provider = value.provider as string; const model = value.model as string;
  const items = raw.map((item) => normalizeCloudItem(item, destination, retention, delivery, provider, model));
  if (items.some((item) => item === null)) return null;
  const attachmentIds = new Set(items.map((item) => item?.attachment_id));
  if (attachmentIds.size !== items.length) return null;
  return {
    ...(value.request_id !== undefined ? { request_id: value.request_id as string | number } : {}),
    destination, retention, delivery, provider, model,
    ...(typeof value.attempt_id === "string" ? { attempt_id: value.attempt_id } : {}),
    ...(hasAttachments ? { attachments: items as import("../shared/protocol").CloudAttachmentManifest[] } : { manifests: items as import("../shared/protocol").CloudAttachmentManifest[] }),
  };
}
function normalizeCloudItem(value: unknown, destination: string, retention: string, delivery: string, provider: string, model: string): import("../shared/protocol").CloudAttachmentManifest | null {
  if (!isRecord(value) || !validId(value.attachment_id) || !safeDisplayName(value.display_name) || !safeEgressText(value.display_name, 255) || !nonNegativeSafeInteger(value.size_bytes) || !validMimeType(value.media_type) || value.destination !== destination || value.retention !== retention || value.delivery !== delivery || typeof value.sha256 !== "string" || !/^[A-Fa-f0-9]{64}$/u.test(value.sha256)) return null;
  if (value.request_id !== undefined && !validRequestId(value.request_id)) return null;
  if (value.provider !== undefined && value.provider !== provider) return null;
  if (value.model !== undefined && value.model !== model) return null;
  return { ...(value.request_id !== undefined ? { request_id: value.request_id as string | number } : {}), attachment_id: value.attachment_id, display_name: value.display_name, size_bytes: Number(value.size_bytes), media_type: value.media_type, destination, retention, delivery, sha256: value.sha256 };
}
function safeEgressText(value: unknown, max = 200): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= max && value.trim() === value
    && !/[\p{Cc}\p{Cf}]/u.test(value)
    && !/\b(?:bearer|token|api[_-]?key|authorization|password|secret|credential)\b/iu.test(value)
    && !/file:\/\//iu.test(value) && !value.includes("\\") && !/(?:^|\s)[A-Za-z]:\//u.test(value) && !/(?:^|\s)\/(?:home|users|tmp|var|etc|private|opt|root)(?:\/|\s|$)/iu.test(value);
}
function safeCloudLabel(value: unknown): value is string {
  return safeEgressText(value) && !/[:/?#@]/u.test(value) && /^[\p{L}\p{N}][\p{L}\p{N} ._-]{0,199}$/u.test(value);
}
function safeCloudDestination(value: unknown): value is string {
  if (typeof value !== "string" || value.length > 2_048 || value.trim() !== value || !safeEgressText(value, 2_048) || /[%?#]/u.test(value) || /\/\.{1,2}(?:\/|$)/u.test(value) || /^https?:\/\/[^/]*@/iu.test(value)) return false;
  let url: URL;
  try { url = new URL(value); } catch { return false; }
  if (url.username || url.password || url.search || url.hash) return false;
  const hostname = url.hostname.toLowerCase();
  const loopback = hostname === "localhost" || /^127(?:\.\d{1,3}){3}$/u.test(hostname) || hostname === "[::1]" || hostname === "::1";
  if (url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) return false;
  if (!loopback && !validDnsHostname(hostname)) return false;
  if (url.pathname.includes("//")) return false;
  const segments = url.pathname.split("/").filter(Boolean);
  if (segments.length > 0 && segments[0] !== "api" && !/^v[1-9]\d*$/u.test(segments[0] ?? "")) return false;
  if (segments.some((segment) => segment === "." || segment === ".." || /^[A-Za-z]:/u.test(segment) || !/^[A-Za-z0-9._~-]+$/u.test(segment))) return false;
  return true;
}
function validDnsHostname(value: string): boolean {
  return value.length <= 253 && value.includes(".") && !/^\d+(?:\.\d+){3}$/u.test(value) && value.split(".").every((label) => label.length >= 1 && label.length <= 63 && /^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$/u.test(label));
}
function safeCloudSlug(value: unknown, max: number): value is string {
  return typeof value === "string" && value.length <= max && /^[A-Za-z0-9][A-Za-z0-9._-]*$/u.test(value) && safeEgressText(value);
}
function safeModelId(value: unknown): value is string {
  return safeModelTargetIdentifier(value, 200);
}
function safeDisplayName(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 255 && value.trim() === value
    && value !== "." && value !== ".." && !/[\\/]|:\/\//u.test(value) && !/[\p{Cc}\p{Cf}]/u.test(value);
}
function validMimeType(value: unknown): value is string {
  return typeof value === "string" && value.length <= 200 && /^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*\/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$/u.test(value);
}
function validExtractionStatus(value: unknown): value is string {
  return typeof value === "string" && /^[a-z][a-z0-9_]{0,63}$/u.test(value);
}
function validCreatedAt(value: unknown): value is string {
  if (typeof value !== "string" || value.length > 35) return false;
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,9})?(?:Z|([+-])(\d{2}):(\d{2}))$/u.exec(value);
  if (!match) return false;
  const year = Number(match[1]); const month = Number(match[2]); const day = Number(match[3]); const hour = Number(match[4]); const minute = Number(match[5]); const second = Number(match[6]); const offsetHour = Number(match[8] ?? 0); const offsetMinute = Number(match[9] ?? 0);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return year >= 1 && month >= 1 && month <= 12 && day >= 1 && day <= (days[month - 1] ?? 0) && hour <= 23 && minute <= 59 && second <= 59 && offsetHour <= 23 && offsetMinute <= 59;
}
function validReadyCapabilities(value: unknown, protocolVersion: unknown): value is Record<string, unknown> {
  if (!isRecord(value) || value.streaming !== true || value.network !== false || value.processing !== "threaded_cancelable") return false;
  const legacy = protocolVersion === "0.5.0" && value.core === undefined;
  if (!legacy && value.core === undefined) return false;
  const expectedKeys = legacy ? ["streaming", "network", "processing", "requests", "events"] : ["streaming", "network", "processing", "core", ...(value.features === undefined ? [] : ["features"])];
  if (!exactStringSet(Object.keys(value), expectedKeys)) return false;
  const core = legacy ? value : value.core;
  if (!isRecord(core) || (!legacy && !exactStringSet(Object.keys(core), ["requests", "events"]))) return false;
  if (!exactStringSet(core.requests, REQUEST_TYPES) || !exactStringSet(core.events, CORE_EVENT_TYPES)) return false;
  if (value.features === undefined) return true;
  return isRecord(value.features) && Object.entries(value.features).every(([name, version]) => /^[a-z][a-z0-9_]{0,63}$/u.test(name) && Number.isSafeInteger(version) && (version as number) > 0);
}
function exactStringSet(value: unknown, expected: readonly string[]): boolean {
  if (!Array.isArray(value) || value.length !== expected.length || value.some((item) => typeof item !== "string")) return false;
  const actual = new Set(value as string[]);
  return actual.size === expected.length && expected.every((item) => actual.has(item));
}
function validHistoryMessages(value: unknown, conversationId: string): boolean {
  return Array.isArray(value) && value.every((item) => {
    if (!isRecord(item) || (item.role !== "user" && item.role !== "assistant") || typeof item.content !== "string") return false;
    if (item.attachment_refs === undefined) return true;
    return Array.isArray(item.attachment_refs) && item.attachment_refs.every((ref) => normalizeAttachmentRef(ref)?.conversation_id === conversationId);
  });
}
function normalizeHistoryRow(item: Record<string, unknown>): HistoryMessage {
  const trace = item.role === "assistant" ? normalizeHistoryTrace(item.turn_trace) : null;
  return {
    id: item.id as string,
    role: item.role as HistoryMessage["role"],
    content: item.content as string,
    ...(Array.isArray(item.attachment_refs) ? { attachment_refs: item.attachment_refs.map(normalizeAttachmentRef) as AttachmentRef[] } : {}),
    ...(trace ? { turn_trace: trace } : {}),
  };
}
function normalizeHistoryTrace(value: unknown): HistoryTurnTrace | null {
  if (!isRecord(value) || !validId(value.turn_id)) return null;
  const { status, started_at, ended_at, phases, tools } = value;
  if (
    (status !== "ok" && status !== "error" && status !== "awaiting_approval" && status !== "cancelled")
    || !traceInteger(started_at) || !traceInteger(ended_at)
    || !Array.isArray(phases) || phases.length > 16
    || !Array.isArray(tools) || tools.length > 12
  ) return null;
  const pickedPhases: HistoryTurnTrace["phases"] = [];
  for (const phase of phases) {
    if (!isRecord(phase) || !traceText(phase.stage, 64) || !traceText(phase.message, 480)
      || !traceInteger(phase.iteration) || phase.iteration > 10_000 || !traceInteger(phase.at)) return null;
    pickedPhases.push({ stage: phase.stage, message: phase.message, iteration: phase.iteration, at: phase.at });
  }
  const pickedTools: HistoryTurnTrace["tools"] = [];
  for (const tool of tools) {
    if (!isRecord(tool) || !traceText(tool.name, 128) || !traceText(tool.status, 64)
      || !traceText(tool.output, 960) || !traceText(tool.target, 360)
      || !traceInteger(tool.at)
      || (tool.duration_ms !== null && (!traceInteger(tool.duration_ms) || tool.duration_ms > 1_000_000_000))) return null;
    pickedTools.push({
      name: tool.name, status: tool.status, output: tool.output, target: tool.target,
      duration_ms: tool.duration_ms, at: tool.at,
    });
  }
  return {
    turn_id: value.turn_id, status, started_at, ended_at, phases: pickedPhases, tools: pickedTools,
    ...(isTurnOutcome(value.outcome) && isRecoveryActions(value.recovery_actions)
      ? { outcome: value.outcome, recovery_actions: value.recovery_actions } : {}),
    ...(validId(value.patch_id) ? { patch_id: value.patch_id } : {}),
  };
}
function isTurnOutcome(value: unknown): value is TurnOutcomeEvent["outcome"] {
  return TURN_OUTCOMES.some((outcome) => outcome === value);
}
function isRecoveryActions(value: unknown): value is TurnOutcomeEvent["recovery_actions"] {
  return Array.isArray(value) && value.length <= RECOVERY_ACTIONS.length
    && value.every((item) => RECOVERY_ACTIONS.some((action) => action === item))
    && new Set(value).size === value.length;
}
function traceInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
function traceText(value: unknown, limit: number): value is string {
  return typeof value === "string" && value.length <= limit && !value.includes("\0") && !value.includes("\x1b");
}
function normalizeApprovalItem(value: unknown): ApprovalItem | null {
  // Tolerante: campos desconocidos se descartan; solo texto acotado.
  if (!isRecord(value)) return null;
  const keys = ["id", "source", "kind", "summary", "risk", "created_at", "project_id", "session_id", "job_id"] as const;
  const out: Record<string, string> = {};
  for (const key of keys) {
    const field = value[key];
    if (typeof field !== "string" || field.length > (key === "summary" ? 2_000 : 256)) return null;
    out[key] = field;
  }
  return out.id ? out as unknown as ApprovalItem : null;
}
function isRecord(value: unknown): value is Record<string, unknown> { return value !== null && typeof value === "object" && !Array.isArray(value); }
function validId(value: unknown): value is string { return typeof value === "string" && value.length > 0 && value.length <= 128 && /^[A-Za-z0-9][A-Za-z0-9._:-]*$/u.test(value); }
function validModelTargetId(value: unknown): value is string { return safeModelTargetIdentifier(value, 512); }
function safeModelTargetIdentifier(value: unknown, max: number): value is string {
  if (typeof value !== "string" || value.length < 1 || value.length > max || !/^[A-Za-z0-9][A-Za-z0-9._:/+-]*$/u.test(value)) return false;
  const lower = value.toLowerCase();
  if (value.includes("://") || value.includes(":/") || value.includes("..") || /(?:^|[/:])[a-z]:/iu.test(value)) return false;
  if (/(?:^|[/])(?:home|users|tmp|var|etc|private|opt|root)(?:[/]|$)/iu.test(value)) return false;
  if (/(?:^|[/])(?:file|https?|ftp|mailto|javascript|data|blob):/iu.test(lower)) return false;
  return !/\b(?:bearer|token|api[_-]?key|authorization|password|secret|credential)\b/iu.test(value);
}
function safeCloudSummary(value: unknown): value is string {
  return safeEgressText(value, 500)
    && !/[\\/]/u.test(value)
    && !/(?:^|[^A-Za-z0-9])[A-Za-z]:[\\/]/u.test(value)
    && !/(?:^|[^A-Za-z0-9])\/(?:home|users|tmp|var|etc|private|opt|root)(?:\/|\b)/iu.test(value)
    && !/file(?:%3a|:)|%(?:2f|5c|3a)/iu.test(value);
}
function validRequestId(value: unknown): value is string | number { return validId(value) || (typeof value === "number" && Number.isSafeInteger(value)); }
function nonNegativeInteger(value: unknown): boolean { return Number.isInteger(value) && Number(value) >= 0; }
function nonNegativeSafeInteger(value: unknown): boolean { return Number.isSafeInteger(value) && Number(value) >= 0; }
function positiveBoundedInteger(value: unknown, max: number): boolean { return Number.isInteger(value) && Number(value) >= 1 && Number(value) <= max; }
function isPermissionMode(value: unknown): value is "ask" | "accept_edits" | "automatic" { return value === "ask" || value === "accept_edits" || value === "automatic"; }
