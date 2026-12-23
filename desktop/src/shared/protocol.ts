// Espejo TypeScript del contrato `nexo.desktop_bridge`.
// Fuente de verdad de integracion: nexo/bridge/protocol.py.
//
// 0.5.0 hace explicito el aislamiento por conversacion: ningun request o
// evento conversacional puede depender de "la conversacion activa" del UI.
// Los nombres wire permanecen en snake_case para no introducir una segunda
// taxonomia entre Electron y Python.

export const CONTRACT_NAME = "nexo.desktop_bridge";
export const PROTOCOL_VERSION = "0.7.0";

import type { MissionExtrasSnapshot } from "./missionExtrasProtocol";
import type { ProcessRow } from "./missionExtrasProtocol";
export { isMissionExtrasSnapshot, pickMissionExtrasSnapshot, type MissionExtrasSnapshot } from "./missionExtrasProtocol";

export const MAX_CONVERSATION_ID_LENGTH = 128;
export const MAX_ATTACHMENT_IDS = 64;
export const MAX_PARALLELISM = 8;

export type RequestId = number | string;
export interface SettingsConfirmation {
  approval_id: string;
  confirmation_token: string;
}

export function isSettingsConfirmation(value: unknown): value is SettingsConfirmation {
  return isPlainObject(value) && typeof value.approval_id === "string"
    && /^hgrant_[a-zA-Z0-9_-]{32}$/.test(value.approval_id)
    && isReviewText(value.confirmation_token, 100);
}

export interface ProjectCloudPolicy {
  confirmation?: SettingsConfirmation;
  project_id: string | null;
  available: boolean;
  enabled: boolean;
  consent_version: string | null;
  current_consent_version: string;
  accepted_at: string | null;
  updated_at: string | null;
  requires_reconsent: boolean;
  reason: string | null;
  configured: boolean;
  inherits_global: boolean;
}

export function isProjectCloudPolicy(value: unknown): value is ProjectCloudPolicy {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const p = value as Record<string, unknown>;
  const text = (v: unknown, cap = 100) => typeof v === "string" && v.length > 0 && v.length <= cap && !/[\u0000-\u001f\u007f]/.test(v);
  return (p.project_id === null || (typeof p.project_id === "string" && /^[a-f0-9]{24}$/.test(p.project_id)))
    && ["available", "enabled", "requires_reconsent", "configured", "inherits_global"].every((k) => typeof p[k] === "boolean")
    && p.available === (p.project_id !== null) && p.inherits_global === !p.configured
    && (!p.enabled || (p.available === true && p.configured === true))
    && text(p.current_consent_version)
    && [p.consent_version, p.accepted_at, p.updated_at].every((v) => v === null || text(v))
    && (p.reason === null || text(p.reason, 1000))
    && (p.confirmation === undefined || isSettingsConfirmation(p.confirmation));
}
export type ConversationId = string;
export type TurnStatus = "ok" | "error" | "awaiting_approval" | "cancelled";
export type RuntimeStatus =
  | "idle"
  | "queued"
  | "running"
  | "awaiting_approval"
  | "failed"
  | "interrupted";
export type ApprovalKind = "patch" | "action" | "plan";
export type CloudApprovalKind = "cloud_fallback" | "provider_egress";
export type PermissionMode = "ask" | "accept_edits" | "automatic";
export type ReasoningEffort = "none" | "low" | "medium" | "high" | "xhigh";
export const TURN_MODES = ["programacion", "depuracion", "explicacion", "revision"] as const;
export const CLOUD_DATA_CATEGORIES = ["prompt_text", "conversation_context", "attachments"] as const;
export const CLOUD_ROUTING_STATUSES = ["none", "returned", "unconfirmed", "awaiting_approval"] as const;
export type CloudDataCategory = (typeof CLOUD_DATA_CATEGORIES)[number];
export type CloudRoutingStatus = (typeof CLOUD_ROUTING_STATUSES)[number];
export type TurnMode = (typeof TURN_MODES)[number];
export type TurnModeControl = "auto" | "pinned";
export function isTurnMode(value: unknown): value is TurnMode { return typeof value === "string" && (TURN_MODES as readonly string[]).includes(value); }
export function isTurnModeControl(value: unknown): value is TurnModeControl { return value === "auto" || value === "pinned"; }
export interface TurnModeState {
  control: TurnModeControl;
  pinned_mode: TurnMode | null;
  effective_mode: TurnMode | null;
}
export function isTurnModeState(value: unknown): value is TurnModeState {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const state = value as Record<string, unknown>;
  return isTurnModeControl(state.control)
    && (state.control === "auto" ? state.pinned_mode === null : isTurnMode(state.pinned_mode))
    && (state.effective_mode === null || isTurnMode(state.effective_mode));
}
export type AttachmentSource = "picker" | "drop" | "clipboard";
export type ModelOrigin = "configured" | "discovered";
export type ModelScope = "local" | "cloud";
export type AttachmentProgressStatus = "copying" | "extracting" | "completed" | "rolling_back";

export interface ConversationSummary {
  conversation_id: ConversationId;
  title: string;
  project_id: string | null;
  primary_working_directory: string | null;
  permission_mode: PermissionMode;
  reasoning_effort: ReasoningEffort;
  model_target_id: string;
  runtime_status: RuntimeStatus;
  queued_position: number | null;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
}

// Deliberadamente no contiene path/source_path/file_url. Es el unico DTO de
// adjuntos que puede cruzar main -> renderer.
export interface AttachmentRef {
  attachment_id: string;
  conversation_id: string;
  display_name: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  source: AttachmentSource;
  extraction_status: string;
  created_at: string;
}

/** Codigo estable de `ModelTarget.blocker` para un target cloud sin licencia (contrato: enums.model_blocker_codes). */
export const MODEL_BLOCKER_CLOUD_LICENSE = "license:cloud_profiles";

export interface ModelTarget {
  target_id: string;
  provider: string;
  model: string;
  display_name: string;
  origin: ModelOrigin;
  scope: ModelScope;
  ready: boolean;
  blocker?: string | null;
  capabilities: string[];
}

export interface PublicCommandDescriptor {
  name: string;
  description: string;
  usage: string;
  arguments: string[];
  keywords: string[];
  available: boolean;
}
export interface CloudAttachmentManifest {
  request_id?: RequestId;
  attachment_id: string;
  display_name: string;
  size_bytes: number;
  media_type: string;
  destination: string;
  retention: string;
  delivery: string;
  sha256: string;
}
export interface CloudEgressManifest {
  request_id?: RequestId;
  destination: string;
  retention: string;
  delivery: string;
  provider: string;
  model: string;
  attempt_id?: string;
  attachments?: CloudAttachmentManifest[];
  manifests?: CloudAttachmentManifest[];
}
export interface AttachmentStageItem {
  source_path: string;
  source: "picker" | "drop" | "clipboard";
}

interface BaseRequest {
  id?: RequestId;
}

interface ConversationRequest extends BaseRequest {
  conversation_id: ConversationId;
}

// --- Requests (renderer -> bridge) ---
export interface HelloRequest extends BaseRequest {
  type: "hello";
  id?: RequestId;
}
export interface ChatRequest extends ConversationRequest {
  type: "chat";
  id?: RequestId;
  conversation_id: string;
  // Vacio es valido cuando attachment_ids contiene al menos un elemento.
  text: string;
  attachment_ids?: string[];
  mission_mode?: MissionMode;
}
export interface ApproveRequest extends ConversationRequest {
  type: "approve";
  id?: RequestId;
  conversation_id: ConversationId;
  turn_id: string;
  job_id: string;
  token?: string;
}
export interface RejectRequest extends ConversationRequest {
  type: "reject";
  id?: RequestId;
  conversation_id: ConversationId;
  turn_id: string;
  job_id: string;
}
export interface CancelRequest extends ConversationRequest {
  type: "cancel";
  id?: RequestId;
  conversation_id: ConversationId;
  turn_id: string;
}
export interface StatusRequest extends ConversationRequest {
  type: "status";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ConversationListRequest extends BaseRequest {
  type: "conversation.list";
  id?: RequestId;
}
export interface ConversationCreateRequest extends BaseRequest {
  type: "conversation.create";
  id?: RequestId;
  title?: string;
}
export interface ConversationActivateRequest extends ConversationRequest {
  type: "conversation.activate";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ConversationGetRequest extends ConversationRequest {
  type: "conversation.get";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ConversationRenameRequest extends ConversationRequest {
  type: "conversation.rename";
  id?: RequestId;
  conversation_id: ConversationId;
  title: string;
}
export interface ConversationArchiveRequest extends ConversationRequest {
  type: "conversation.archive";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ConversationRestoreRequest extends ConversationRequest {
  type: "conversation.restore";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ConversationDeleteRequest extends ConversationRequest {
  type: "conversation.delete";
  id?: RequestId;
  conversation_id: ConversationId;
  // Decision reforzada y optimistic lock del catalogo visible al usuario.
  confirmation: string;
  expected_updated_at: string;
}
export interface AttachmentStageRequest extends ConversationRequest {
  type: "attachment.stage";
  conversation_id: string;
  id: RequestId;
  operation_id: string;
  // Solo main construye source_path. Nunca se expone al renderer.
  items: AttachmentStageItem[];
}
export interface AttachmentRemoveRequest extends ConversationRequest {
  type: "attachment.remove";
  id?: RequestId;
  conversation_id: ConversationId;
  attachment_id: string;
}
export interface AttachmentCancelRequest extends ConversationRequest {
  type: "attachment.cancel";
  conversation_id: ConversationId;
  id: RequestId;
  operation_id: string;
}
export interface AttachmentThumbnailRequest extends ConversationRequest {
  type: "attachment.thumbnail";
  id: RequestId;
  conversation_id: ConversationId;
  attachment_id: string;
}
export interface AttachmentOpenRequest extends ConversationRequest {
  type: "attachment.open";
  id?: RequestId;
  conversation_id: ConversationId;
  attachment_id: string;
}
export interface AttachmentRevealRequest extends ConversationRequest {
  type: "attachment.reveal";
  id?: RequestId;
  conversation_id: ConversationId;
  attachment_id: string;
}
export interface AttachmentExtractionRequest extends ConversationRequest {
  type: "attachment.extraction";
  id?: RequestId;
  conversation_id: ConversationId;
  attachment_id: string;
}
/** Feature `attachment_extraction_edit`: corrige el preview extraido con comparacion de revision. */
export interface AttachmentExtractionUpdateRequest extends ConversationRequest {
  type: "attachment.extraction.update";
  id?: RequestId;
  conversation_id: string;
  attachment_id: string;
  preview: string;
  expected_revision: number;
}
export interface ModelListRequest extends ConversationRequest {
  type: "model.list";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ModelSetRequest extends ConversationRequest {
  type: "model.set";
  id?: RequestId;
  conversation_id: string;
  model_id: string;
}
export interface EffortSetRequest extends ConversationRequest {
  type: "effort.set";
  id?: RequestId;
  conversation_id: ConversationId;
  effort: ReasoningEffort;
}
export interface CommandsListRequest extends ConversationRequest {
  type: "commands.list";
  id?: RequestId;
  conversation_id: ConversationId;
}
// The value is accepted only for this single request. It must never appear in
// a BridgeEvent, persisted renderer state, or a log entry.
export interface CredentialsListRequest extends ConversationRequest {
  type: "credentials.list";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface CredentialsSetRequest extends ConversationRequest {
  type: "credentials.set";
  id?: RequestId;
  conversation_id: ConversationId;
  credential_name: string;
  secret: string;
}
export interface CredentialsDeleteRequest extends ConversationRequest {
  type: "credentials.delete";
  id?: RequestId;
  conversation_id: ConversationId;
  credential_name: string;
}
export interface ParallelismSetRequest extends BaseRequest {
  type: "parallelism.set";
  id?: RequestId;
  parallelism: number;
}
export interface PermissionSetRequest extends ConversationRequest {
  type: "permission.set";
  id?: RequestId;
  conversation_id: ConversationId;
  mode: PermissionMode;
  warning_accepted?: boolean;
  apply?: "interrupt_now" | "next_turn";
}
export interface WorkingDirectoryAddRequest extends ConversationRequest {
  type: "working_directory.add";
  id?: RequestId;
  conversation_id: ConversationId;
  path: string;
  approval_id?: string;
  confirmation_token?: string;
  turn_id?: string;
}
export interface ProjectOpenRequest extends ConversationRequest {
  type: "project.open";
  id?: RequestId;
  conversation_id: ConversationId;
  path: string;
  approval_id?: string;
  confirmation_token?: string;
  turn_id?: string;
}
export interface ToolRunRequest extends ConversationRequest {
  type: "tool.run";
  id?: RequestId;
  conversation_id: ConversationId;
  name: string;
  args?: Record<string, unknown>;
  approval_id?: string;
  confirmation_token?: string;
  turn_id?: string;
}
export interface SearchCancelRequest extends ConversationRequest {
  type: "search.cancel";
  id?: RequestId;
  conversation_id: ConversationId;
  search_id: string;
}
export interface ApprovalItem {
  id: string;
  source: string;
  kind: string;
  summary: string;
  risk: string;
  created_at: string;
  project_id: string;
  session_id: string;
  job_id: string;
}
export interface ApprovalListRequest extends ConversationRequest {
  type: "approval.list";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface ApprovalActionRequest extends ConversationRequest {
  type: "approval.action";
  id?: RequestId;
  conversation_id: ConversationId;
  operation: "open" | "approve" | "reject";
  approval_id: string;
  grant_id?: string;
  confirmation_token?: string;
}
export interface ApprovalActionResult {
  status: "opened" | "approval_required" | "approved" | "rejected";
  target_conversation_id: string | null;
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
  details: Record<string, unknown>;
}
export interface ApprovalActionResultEvent extends ConversationEvent {
  type: "approval.action.result";
  id?: RequestId;
  conversation_id: ConversationId;
  result: ApprovalActionResult;
}
export function isApprovalActionResult(value: unknown): value is ApprovalActionResult {
  if (value === null || typeof value !== "object") return false;
  const r = value as Record<string, unknown>;
  return ["opened", "approval_required", "approved", "rejected"].includes(String(r.status))
    && ["target_conversation_id", "approval_id", "confirmation_token", "expires_at"].every((key) => r[key] === null || (typeof r[key] === "string" && (r[key] as string).length <= 300))
    && r.details !== null && typeof r.details === "object" && !Array.isArray(r.details)
    && (r.status !== "approval_required" || (typeof r.approval_id === "string" && typeof r.confirmation_token === "string" && typeof r.expires_at === "string"));
}
export interface ApprovalGetRequest extends ConversationRequest {
  type: "approval.get";
  id?: RequestId;
  conversation_id: ConversationId;
  approval_id: string;
}

export interface ShutdownRequest extends BaseRequest {
  type: "shutdown";
  id?: RequestId;
}

export interface GraphGetRequest extends ConversationRequest {
  conversation_id: string;
  id?: RequestId;
  type: "graph.get";
  max_nodes?: number;
}
export interface GraphRebuildRequest extends ConversationRequest {
  conversation_id: string;
  id?: RequestId;
  type: "graph.rebuild";
  max_nodes?: number;
}
export interface GraphImpactRequest extends ConversationRequest {
  conversation_id: string;
  id?: RequestId;
  type: "graph.impact";
  paths: string[];
}
export interface GraphSubgraphRequest extends ConversationRequest {
  conversation_id: string;
  id?: RequestId;
  type: "graph.subgraph";
  root: string;
  max_nodes?: number;
}
export interface GraphAskRequest extends ConversationRequest {
  conversation_id: string;
  id?: RequestId;
  type: "graph.ask";
  question: string;
  selected_id?: string;
}
export type GraphRequest = GraphGetRequest | GraphRebuildRequest | GraphImpactRequest | GraphSubgraphRequest | GraphAskRequest;

export type BridgeRequest = RecoveryDecideRequest | MissionCancelRequest | MissionResumeRequest | MemoryActionRequest | ModelActionRequest | ReleaseChannelRequest | GraphRequest
  | CloudPolicyGetRequest | CloudPolicySetRequest
  | IsolationGetRequest | IsolationSetRequest
  | ReviewGetRequest | ReviewWorktreeRemoveRequest
  | ProcessSubscribeRequest | ProcessUnsubscribeRequest | MissionGetRequest | MissionListRequest | MissionReportRequest | MissionSubagentsRequest | ProcListRequest | PatchListRequest | MemoryGetRequest | ObservabilityGetRequest
  | LibraryGetRequest | LibrarySkillSetRequest | DiagnosticsGetRequest | DiagnosticsRunRequest | DiagnosticsActionRequest
  | LibraryActionPrepareRequest | LibraryActionCommitRequest
  | ModeGetRequest | ModeSetRequest
  | HelloRequest
  | ChatRequest
  | ApproveRequest
  | RejectRequest
  | CancelRequest
  | StatusRequest
  | ConversationListRequest
  | ConversationCreateRequest
  | ConversationActivateRequest
  | ConversationGetRequest
  | ConversationHistoryGetRequest
  | ConversationRenameRequest
  | ConversationArchiveRequest
  | ConversationRestoreRequest
  | ConversationDeleteRequest
  | AttachmentStageRequest
  | AttachmentRemoveRequest
  | AttachmentCancelRequest
  | AttachmentThumbnailRequest
  | AttachmentOpenRequest
  | AttachmentRevealRequest
  | AttachmentExtractionRequest
  | AttachmentExtractionUpdateRequest
  | ModelListRequest
  | ModelSetRequest
  | EffortSetRequest
  | CommandsListRequest
  | CredentialsListRequest
  | CredentialsSetRequest
  | CredentialsDeleteRequest
  | ParallelismSetRequest
  | PermissionSetRequest
  | WorkingDirectoryAddRequest
  | ProjectOpenRequest
  | ToolRunRequest
  | SearchCancelRequest
  | ApprovalListRequest
  | ApprovalActionRequest
  | ApprovalGetRequest
  | ShutdownRequest;

export type RequestType =
  | "conversation.history.get"
  | "cloud.policy.get" | "cloud.policy.set"
  | "isolation.get" | "isolation.set"
  | "review.get" | "review.worktree.remove"
  | "proc.subscribe" | "proc.unsubscribe"
  | "mission.get" | "mission.list" | "mission.report.get" | "mission.subagents.get" | "proc.list" | "patch.list" | "memory.get" | "observability.get"
  | "library.get" | "library.skill.set" | "diagnostics.get" | "diagnostics.run" | "diagnostics.action"
  | "mission.cancel"
  | "mission.resume"
  | "recovery.decide"
  | "memory.action"
  | "model.action"
  | "release.channel"
  | "library.action.prepare" | "library.action.commit"
  | "mode.get" | "mode.set"
  | "graph.get" | "graph.rebuild" | "graph.impact" | "graph.subgraph" | "graph.ask"
  | "hello" | "chat" | "approve" | "reject" | "cancel" | "status"
  | "conversation.get" | "conversation.list" | "conversation.create" | "conversation.activate"
  | "conversation.rename" | "conversation.archive" | "conversation.restore" | "conversation.delete"
  | "attachment.stage" | "attachment.remove" | "attachment.cancel" | "attachment.thumbnail"
  | "attachment.open" | "attachment.reveal" | "attachment.extraction" | "attachment.extraction.update"
  | "model.list" | "model.set" | "effort.set" | "commands.list" | "credentials.list" | "credentials.set" | "credentials.delete" | "parallelism.set"
  | "permission.set" | "working_directory.add" | "project.open" | "tool.run" | "search.cancel" | "approval.list" | "approval.get" | "approval.action" | "shutdown";

// --- Events (bridge -> renderer) ---
interface ConversationEvent {
  conversation_id: ConversationId;
}

export interface ReadyEvent {
  type: "ready";
  contract: string;
  protocol: string;
  capabilities: {
    streaming: true;
    network: false;
    processing: "threaded_cancelable";
    core: { requests: string[]; events: string[] };
    features: Record<string, number>;
  };
}
export interface AckEvent {
  type: "ack";
  id?: RequestId;
  conversation_id?: ConversationId;
  operation_id?: string;
}
export interface BusyEvent {
  type: "busy";
  id?: RequestId;
  conversation_id: ConversationId;
}
export interface TurnStartEvent extends ConversationEvent {
  type: "turn.start";
  conversation_id: ConversationId;
  turn_id: string;
}
export interface PhaseEvent extends ConversationEvent {
  type: "phase";
  conversation_id: ConversationId;
  turn_id: string;
  stage: string;
  message: string;
  iteration: number;
}
export interface DraftResetEvent extends ConversationEvent {
  type: "draft.reset";
  conversation_id: ConversationId;
  turn_id: string;
  draft_seq: number;
}
export interface TokenEvent extends ConversationEvent {
  type: "token";
  conversation_id: ConversationId;
  turn_id: string;
  draft_seq: number;
  text: string;
}
export interface ApprovalEvent<K extends ApprovalKind | CloudApprovalKind = ApprovalKind | CloudApprovalKind> extends ConversationEvent {
  risk_level?: "low" | "medium" | "high";
  risk_class?: string;
  risk_reason?: string;
  type: "approval";
  conversation_id: ConversationId;
  turn_id: string;
  kind: K;
  confirm_strict: boolean;
  confirmation_token?: string;
  summary: string;
  job_id?: string;
  files?: string[];
  diff?: string;
  egress?: CloudEgressManifest;
}
export type UiApprovalEvent = ApprovalEvent<ApprovalKind | CloudApprovalKind>;
export interface MessageEvent extends ConversationEvent {
  type: "message";
  conversation_id: ConversationId;
  turn_id: string;
  text: string;
}
export interface TurnEndEvent extends ConversationEvent {
  type: "turn.end";
  conversation_id: ConversationId;
  turn_id: string;
  status: TurnStatus;
}
export interface TurnOutcomeEvent extends ConversationEvent {
  type: "turn.outcome";
  conversation_id: ConversationId;
  turn_id: string;
  outcome: "ok" | "partial" | "needs_input" | "provider_unavailable" | "validation_blocked" | "unsafe";
  recovery_actions: Array<"retry" | "use_more_capable_model" | "configure_provider" | "provide_input" | "view_diagnostic">;
}
// Unica copia TS de los modos de mision: el test de drift la compara con el contrato JSON.
export const MISSION_MODES = ["EXPLORE", "PLAN", "BUILD", "REVIEW", "DEBUG", "AUTONOMOUS"] as const;
export type MissionMode = (typeof MISSION_MODES)[number];
export function isMissionMode(value: unknown): value is MissionMode {
  return typeof value === "string" && (MISSION_MODES as readonly string[]).includes(value);
}
export type TurnLayerId = "turn" | "context" | "model" | "prepass" | "security" | "changes" | "validation" | "memory" | "evidence";
/** Codigo estable de los textos fijos del bridge; el renderer los traduce (es/en). `summary` queda como respaldo. */
export const TURN_LAYER_CODES = ["plan", "instructions", "applied", "used", "tool_results"] as const;
export type TurnLayerCode = (typeof TURN_LAYER_CODES)[number];
export function isTurnLayerCode(value: unknown): value is TurnLayerCode {
  return typeof value === "string" && (TURN_LAYER_CODES as readonly string[]).includes(value);
}
export interface TurnLayer {
  id: TurnLayerId;
  summary: string;
  code?: TurnLayerCode;
  count?: number;
  facts: string[];
}
export interface TurnDetails {
  context_used_tokens?: number | null;
  context_limit_tokens?: number | null;
  mission_mode: MissionMode | null;
  context_paths: string[];
  risk_class: string | null;
  risk_reason: string | null;
  patch_id: string | null;
  changed_paths: string[];
  rollback_available: boolean;
  diff: string | null;
  layers: TurnLayer[];
}
export interface TurnDetailsEvent extends ConversationEvent {
  type: "turn.details";
  conversation_id: ConversationId;
  turn_id: string;
  details: TurnDetails;
}
export interface ErrorEvent {
  type: "error";
  message: string;
  conversation_id?: ConversationId;
  turn_id?: string;
  id?: RequestId;
  operation_id?: string;
  code?: string;
}
export interface StatusEvent extends ConversationEvent {
  type: "status";
  conversation_id: ConversationId;
  snapshot: Record<string, unknown>;
}
export interface RuntimeStatusEvent extends ConversationEvent {
  type: "runtime.status";
  conversation_id: string;
  status: RuntimeStatus;
  operation_id?: string;
  turn_id?: string;
  recovery?: boolean;
}
export interface QueuedPositionEvent extends ConversationEvent {
  type: "queued_position";
  conversation_id: string;
  operation_id: string;
  position: number;
}
export interface ConversationCatalogEvent {
  type: "conversation.catalog";
  conversations: ConversationSummary[];
  active_conversation_id: ConversationId | null;
}
export interface ConversationChangedEvent extends ConversationEvent {
  type: "conversation.changed";
  conversation_id: ConversationId;
  conversation: ConversationSummary;
  change: string;
}
export interface ConversationDeletedEvent extends ConversationEvent {
  type: "conversation.deleted";
  conversation_id: ConversationId;
  deleted_conversation_id: ConversationId;
}
export interface ConversationScopeEvent extends ConversationEvent {
  type: "conversation.scope";
  conversation_id: ConversationId;
  scope: Record<string, unknown>;
}
export interface ConversationHistoryEvent extends ConversationEvent {
  type: "conversation.history";
  conversation_id: ConversationId;
  messages: Array<{ role: "user" | "assistant"; content: string; attachment_refs?: AttachmentRef[] }>;
}
export interface HistoryMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  attachment_refs?: AttachmentRef[];
  turn_trace?: HistoryTurnTrace;
}
export interface HistoryTurnTrace {
  turn_id: string;
  status: TurnStatus;
  started_at: number;
  ended_at: number;
  phases: Array<{ stage: string; message: string; iteration: number; at: number }>;
  tools: Array<{ name: string; status: string; output: string; target: string; duration_ms: number | null; at: number }>;
  outcome?: TurnOutcomeEvent["outcome"];
  recovery_actions?: TurnOutcomeEvent["recovery_actions"];
  patch_id?: string;
}
export interface ConversationHistoryGetRequest extends ConversationRequest {
  type: "conversation.history.get";
  conversation_id: ConversationId;
  id?: RequestId;
  before?: string;
  limit?: number;
}
export interface ConversationHistoryPageEvent extends ConversationEvent {
  type: "conversation.history.page";
  conversation_id: ConversationId;
  id?: RequestId;
  messages: HistoryMessage[];
  generation: string;
  total: number;
  next_before: string | null;
  reset: boolean;
}
export interface AttachmentStagedEvent extends ConversationEvent {
  type: "attachment.staged";
  conversation_id: string;
  id: RequestId;
  operation_id: string;
  attachments: AttachmentRef[];
}
export interface AttachmentProgressEvent extends ConversationEvent {
  type: "attachment.progress";
  conversation_id: string;
  id: RequestId;
  operation_id: string;
  progress: AttachmentProgress;
}
export interface AttachmentProgress {
  item_index: number;
  item_count: number;
  name?: string;
  completed_bytes?: number;
  total_bytes?: number;
  status?: AttachmentProgressStatus;
}
export interface AttachmentRemovedEvent extends ConversationEvent {
  type: "attachment.removed";
  conversation_id: ConversationId;
  id: RequestId;
  attachment_id: string;
}
export interface AttachmentThumbnailEvent extends ConversationEvent {
  type: "attachment.thumbnail.result";
  conversation_id: ConversationId;
  id: RequestId;
  attachment_id: string;
  thumbnail: {
    mime_type: string;
    width?: number;
    height?: number;
    data_base64: string;
  };
}
export interface AttachmentOpenedEvent extends ConversationEvent {
  type: "attachment.opened";
  conversation_id: ConversationId;
  id: RequestId;
  attachment_id: string;
}
export interface AttachmentRevealedEvent extends ConversationEvent {
  type: "attachment.revealed";
  conversation_id: ConversationId;
  id: RequestId;
  attachment_id: string;
}
export interface AttachmentExtractionResultEvent extends ConversationEvent {
  type: "attachment.extraction.result";
  conversation_id: ConversationId;
  id: RequestId;
  attachment_id: string;
  extraction: Record<string, unknown>;
}

/** Nombre de la feature negociada en `ready.capabilities.features`. */
export const ATTACHMENT_EXTRACTION_EDIT_FEATURE = "attachment_extraction_edit";
/** Limite del texto corregido (el del artefacto durable del runtime). */
export const MAX_EXTRACTION_CORRECTION_CHARS = 100_000;
/** Los `code` de error de `attachment.extraction.update` llevan siempre este prefijo. */
export const EXTRACTION_UPDATE_ERROR_PREFIX = "extraction_update_";

/** Campo opcional `artifact` del resultado de extraccion: preview integro y revision vigente. */
export interface AttachmentArtifactView {
  phase: string;
  depth: string;
  extractor: string;
  preview: string;
  warnings: string[];
  provenance: { source: string; mime_type: string; size_bytes: number };
  degraded_reason: string | null;
  revision: number;
  corrected_at: string | null;
}

/** Lee `extraction.artifact` con comprobacion defensiva de forma; null si falta o no es valido. */
export function attachmentArtifactOf(extraction: Record<string, unknown> | null | undefined): AttachmentArtifactView | null {
  const value = extraction?.artifact;
  if (value === null || typeof value !== "object" || Array.isArray(value)) return null;
  const artifact = value as Record<string, unknown>;
  const provenance = artifact.provenance;
  if (provenance === null || typeof provenance !== "object" || Array.isArray(provenance)) return null;
  const source = provenance as Record<string, unknown>;
  if (typeof artifact.phase !== "string" || typeof artifact.depth !== "string" || typeof artifact.extractor !== "string" || typeof artifact.preview !== "string") return null;
  if (!Array.isArray(artifact.warnings) || !artifact.warnings.every((warning) => typeof warning === "string")) return null;
  if (!Number.isSafeInteger(artifact.revision) || (artifact.revision as number) < 1) return null;
  if (typeof source.source !== "string" || typeof source.mime_type !== "string" || !Number.isSafeInteger(source.size_bytes)) return null;
  if (artifact.degraded_reason !== null && typeof artifact.degraded_reason !== "string") return null;
  if (artifact.corrected_at !== null && typeof artifact.corrected_at !== "string") return null;
  return {
    phase: artifact.phase, depth: artifact.depth, extractor: artifact.extractor, preview: artifact.preview,
    warnings: [...(artifact.warnings as string[])],
    provenance: { source: source.source, mime_type: source.mime_type, size_bytes: source.size_bytes as number },
    degraded_reason: artifact.degraded_reason as string | null, revision: artifact.revision as number, corrected_at: artifact.corrected_at as string | null,
  };
}
export interface ModelsEvent extends ConversationEvent {
  type: "model.catalog";
  conversation_id: ConversationId;
  models: ModelTarget[];
}
export interface ModelChangedEvent extends ConversationEvent {
  type: "model.changed";
  conversation_id: ConversationId;
  model: ModelTarget;
}
export interface EffortChangedEvent extends ConversationEvent {
  type: "effort.changed";
  conversation_id: ConversationId;
  effort: ReasoningEffort;
}
export interface CommandsEvent extends ConversationEvent {
  type: "commands.catalog";
  conversation_id: ConversationId;
  commands: PublicCommandDescriptor[];
}
export interface CredentialDescriptor {
  name: string;
  hint: string;
  storage: "" | "dpapi" | "keyring" | "file" | "environment";
  source: "store" | "environment" | "missing";
  updated_at: string;
  profiles: string[];
}
export interface CredentialsEvent extends ConversationEvent {
  type: "credentials.catalog";
  conversation_id: ConversationId;
  credentials: CredentialDescriptor[];
}
export interface CredentialChangedEvent extends ConversationEvent {
  type: "credential.changed";
  conversation_id: ConversationId;
  credential_name: string;
  action: "saved" | "deleted";
}
export interface ParallelismChangedEvent {
  type: "parallelism.changed";
  parallelism: number;
}
export interface PermissionWarningEvent extends ConversationEvent {
  type: "permission.warning";
  conversation_id: ConversationId;
  mode: PermissionMode;
  warning: string;
}
export interface PermissionChangeEvent extends ConversationEvent {
  type: "permission.change";
  conversation_id: ConversationId;
  mode: PermissionMode;
  status: "applied" | "requires_decision" | "pending_next_turn";
  choices?: Array<"interrupt_now" | "next_turn">;
}
export interface ApprovalListResultEvent extends ConversationEvent {
  type: "approval.list.result";
  id?: RequestId;
  conversation_id: ConversationId;
  items: ApprovalItem[];
}
export interface ApprovalGetResultEvent extends ConversationEvent {
  type: "approval.get.result";
  id?: RequestId;
  conversation_id: ConversationId;
  item: ApprovalItem | null;
}
export interface ToolCallDetails {
  args?: Record<string, unknown>;
  duration_ms?: number | null;
}
export interface ToolResultEvent extends ConversationEvent {
  type: "tool.result";
  conversation_id: ConversationId;
  id?: RequestId;
  name: string;
  result: Record<string, unknown> & ToolCallDetails;
  turn_id?: string;
}
export interface ActivityEvent extends ConversationEvent {
  type: "activity";
  conversation_id: ConversationId;
  kind: string;
  payload: Record<string, unknown>;
}
export interface LogEvent {
  type: "log";
  level: string;
  message: string;
}

export interface GraphSnapshotEvent extends ConversationEvent {
  conversation_id: string;
  type: "graph.snapshot";
  id?: RequestId;
  snapshot: Record<string, unknown>;
}
export interface GraphProgressEvent extends ConversationEvent {
  conversation_id: string;
  type: "graph.progress";
  id?: RequestId;
  phase: "started" | "completed";
}
export interface GraphImpactEvent extends ConversationEvent {
  conversation_id: string;
  type: "graph.impact.result";
  id?: RequestId;
  impact: Record<string, unknown>;
}
export interface GraphSubgraphEvent extends ConversationEvent {
  conversation_id: string;
  type: "graph.subgraph.result";
  id?: RequestId;
  subgraph: Record<string, unknown>;
}
export interface GraphAnswerEvent extends ConversationEvent {
  conversation_id: string;
  type: "graph.answer";
  id?: RequestId;
  answer: Record<string, unknown>;
}
export type GraphEvent = GraphSnapshotEvent | GraphProgressEvent | GraphImpactEvent | GraphSubgraphEvent | GraphAnswerEvent;

export interface ModeGetRequest extends ConversationRequest {
  type: "mode.get";
  conversation_id: string;
  id?: RequestId;
}
export interface CloudPolicyGetRequest extends ConversationRequest {
  type: "cloud.policy.get";
  conversation_id: string;
  id?: RequestId;
  project_id?: string;
}
export interface CloudPolicySetRequest extends ConversationRequest {
  type: "cloud.policy.set";
  conversation_id: string;
  id?: RequestId;
  enabled: boolean;
  consent_version: string;
  project_id?: string;
  prepare?: boolean;
  approval_id?: string;
  confirmation_token?: string;
}
export interface CloudPolicyChangedEvent extends ConversationEvent {
  type: "cloud.policy.changed";
  conversation_id: string;
  id?: RequestId;
  policy: ProjectCloudPolicy;
}
export const SANDBOX_MODES = ["untrusted_only", "auto", "strict"] as const;
export type SandboxMode = typeof SANDBOX_MODES[number];
export const SANDBOX_PROVIDERS = ["auto", "none", "container", "docker", "podman", "wsl2", "bwrap"] as const;
export type SandboxProvider = typeof SANDBOX_PROVIDERS[number];
export const SANDBOX_SESSIONS = ["oneshot", "persistent"] as const;
export type SandboxSession = typeof SANDBOX_SESSIONS[number];
export const isSandboxMode = (value: unknown): value is SandboxMode => (SANDBOX_MODES as readonly unknown[]).includes(value);
export const isSandboxSession = (value: unknown): value is SandboxSession => (SANDBOX_SESSIONS as readonly unknown[]).includes(value);
export interface IsolationPreferences {
  mode: SandboxMode;
  provider: SandboxProvider;
  image: string;
  memory: string;
  cpus: string;
  pids_limit: number;
  session: SandboxSession;
  host_on_approval: boolean;
}
export interface IsolationStatus {
  kind: string;
  provider: string;
  available: boolean;
  real: boolean;
  can_execute: boolean;
  wrapper_ready: boolean;
  reason: string | null;
  risk_profile: string | null;
}
export interface IsolationView {
  confirmation?: SettingsConfirmation;
  preferences: IsolationPreferences;
  status: IsolationStatus;
  restart_required: boolean;
  env_locked: string[];
}
export interface IsolationGetRequest extends ConversationRequest {
  type: "isolation.get";
  conversation_id: string;
  id?: RequestId;
}
export interface IsolationSetRequest extends ConversationRequest {
  type: "isolation.set";
  conversation_id: string;
  id?: RequestId;
  mode?: SandboxMode;
  provider?: SandboxProvider;
  image?: string;
  memory?: string;
  cpus?: string;
  pids_limit?: number;
  session?: SandboxSession;
  host_on_approval?: boolean;
  prepare?: boolean;
  approval_id?: string;
  confirmation_token?: string;
}
export interface IsolationChangedEvent extends ConversationEvent {
  type: "isolation.changed";
  conversation_id: string;
  id?: RequestId;
  isolation: IsolationView;
}
export interface LibraryGetRequest extends ConversationRequest {
  type: "library.get";
  conversation_id: string;
  id?: RequestId;
}
export interface LibrarySkillSetRequest extends ConversationRequest {
  type: "library.skill.set";
  conversation_id: string;
  id?: RequestId;
  skill_id: string;
  enabled: boolean;
}
export interface DiagnosticsGetRequest extends ConversationRequest {
  type: "diagnostics.get";
  conversation_id: string;
  id?: RequestId;
}
export interface DiagnosticsRunRequest extends ConversationRequest {
  type: "diagnostics.run";
  conversation_id: string;
  id?: RequestId;
  check: "doctor" | "product";
}
export interface LibraryView {
  project_root: string;
  skills: {
    entries: Array<{ id: string; name: string; version: string; description: string; source: string; status: string; reason: string | null; enabled: boolean;
      digest_sha256: string | null; tools: string[]; trust_level: string; allowed_modes: string[] }>;
    invalid: number;
  };
  extras: {
    installed: Array<{ id: string; name: string; version: string; status: string; path: string; tree_sha256: string | null }>;
    catalog: Array<{ id: string; name: string; description: string; size: string; platforms: string[]; integrity: string; installation: string; installed: boolean }>;
  };
  plugins: {
    entries: Array<{ id: string; name: string; version: string; description: string; status: string; reason: string | null; digest_sha256: string | null; commands: string[]; source: string; path: string }>;
    allowlist_active: boolean;
    workspace_plugins_enabled: boolean;
  };
  hooks?: {
    entries: Array<{ id: string; origin: string; phase: string; status: string; digest_sha256: string | null;
      authorization: string; approved: boolean; on_failure: string; last_status: string; last_reason: string;
      last_output: string; last_run_at: string }>;
    truncated: boolean;
    error: string | null;
  };
  mcp: {
    protocol_version: string;
    tools: Array<{ name: string; description: string; risk_class: string; requires_approval: boolean }>;
    pending_approvals: Array<{ approval_id: string; tool: string; risk_class: string }>;
    pending_error: string | null;
    command: string;
    outgoing?: {
      config_path: string;
      error: string | null;
      servers: Array<{ name: string; disabled: boolean; connected: boolean; command: string; config_digest: string | null; tools: string[]; tool_count: number }>;
    };
  };
}
export interface DiagnosticsView {
  nexo_version: string;
  protocol_version: string;
  project_root: string;
  data_dir: string;
  license: { edition: string; status: string; source: string; expires_at: string | null; degraded_to_free: boolean; enforcement: string | null };
  isolation: { available: boolean; kind: string; provider: string; real: boolean; reason: string | null; risk_profile: string | null };
  api: { host: string; port: number; listening: boolean };
  updates: { current_version: string; check_available: boolean };
}
export interface DiagnosticsCheck {
  name: string;
  status: string;
  message: string;
  detail: string | null;
  optional: boolean;
}
export interface DiagnosticsReport {
  kind: "doctor" | "product";
  status: string;
  checks: DiagnosticsCheck[];
  json_path: string | null;
  markdown_path: string | null;
}
export interface LibrarySnapshotEvent extends ConversationEvent {
  type: "library.snapshot";
  conversation_id: string;
  id?: RequestId;
  library: LibraryView;
}
export interface DiagnosticsSnapshotEvent extends ConversationEvent {
  type: "diagnostics.snapshot";
  conversation_id: string;
  id?: RequestId;
  diagnostics: DiagnosticsView;
}
export interface DiagnosticsProgressEvent extends ConversationEvent {
  type: "diagnostics.progress";
  conversation_id: string;
  id?: RequestId;
  check: DiagnosticsCheck;
}
export interface DiagnosticsReportEvent extends ConversationEvent {
  type: "diagnostics.report";
  conversation_id: string;
  id?: RequestId;
  report: DiagnosticsReport;
}
export interface MemoryGetRequest extends ConversationRequest {
  type: "memory.get";
  conversation_id: string;
  id?: RequestId;
}
export interface ObservabilityGetRequest extends ConversationRequest {
  type: "observability.get";
  conversation_id: string;
  id?: RequestId;
}
export interface MemoryView {
  operational: {
    available: boolean;
    failures: Array<{ module: string; signature: string; fix: string | null; confidence: number; observations: number; stable: boolean; last_seen: string }>;
    repairs: Array<{ module: string; change: string; tests_passed: boolean; confidence: number; observations: number; last_seen: string }>;
    preferences: Array<{ key: string; value: string }>;
  };
  risk: Array<{ module: string; score: number }>;
  dream: { available: boolean; due: boolean; last_dream_at: string | null; seconds_until_due: number | null; turns_until_due: number | null; reasons: string[] };
  index: { available: boolean; file_count: number; chunk_count: number; updated_at: string | null; truncated: boolean; semantic_search: boolean; embedding_backend: string | null };
}
export interface ObservabilityView {
  data_dir: string;
  activity_log: { available: boolean; lines: Array<{ at: string; level: string; message: string }>; truncated: boolean };
  egress: Array<{ kind: "web" | "provider"; at: string | null; target: string; event: string; detail: string | null }>;
  provider_egress_scope: "session" | "persistent";
  locks: Array<{ target: string; owner_job_id: string; mode: string; state: string; expires_at: string | null; expired: boolean }>;
  runs: Array<{ job_id: string; kind: string; objective: string; status: string; model: string | null; tokens: number | null; created_at: string; updated_at: string }>;
  metrics: {
    missions_total: number; missions_completed: number; missions_failed: number; missions_blocked: number; security_blocks: number;
    estimated_tokens: number; success_rate: number; average_duration_seconds: number; models: Array<{ model: string; jobs: number }>;
  };
}
export interface MemorySnapshotEvent extends ConversationEvent {
  type: "memory.snapshot";
  conversation_id: string;
  id?: RequestId;
  memory: MemoryView;
}
export interface ObservabilitySnapshotEvent extends ConversationEvent {
  type: "observability.snapshot";
  conversation_id: string;
  id?: RequestId;
  observability: ObservabilityView;
}
export interface MissionCatalogRow {
  conversation_id: string; conversation_title: string; archived: boolean; mission_id: string;
  goal: string; status: MissionProjectionStatus; updated_at: string; active: boolean;
}
export interface MissionCatalog { missions: MissionCatalogRow[]; next_offset: number | null; truncated: boolean }
export interface MissionReport { filename: string; content: string; truncated: boolean }
export interface MissionListRequest extends ConversationRequest {
  type: "mission.list";
  conversation_id: string;
  id?: RequestId;
  offset?: number;
  limit?: number;
}
export interface MissionReportRequest extends ConversationRequest {
  type: "mission.report.get";
  conversation_id: string;
  id?: RequestId;
  mission_id: string;
}
export interface MissionCatalogEvent extends ConversationEvent {
  type: "mission.catalog";
  conversation_id: string;
  id?: RequestId;
  catalog: MissionCatalog;
}
export interface MissionReportEvent extends ConversationEvent {
  type: "mission.report";
  conversation_id: string;
  id?: RequestId;
  report: MissionReport;
}
export interface MissionSubagentsRequest extends ConversationRequest {
  type: "mission.subagents.get";
  conversation_id: string;
  id?: RequestId;
  mission_id?: string;
}
export interface ProcListRequest extends ConversationRequest {
  type: "proc.list";
  conversation_id: string;
  id?: RequestId;
}
export interface PatchListRequest extends ConversationRequest {
  type: "patch.list";
  conversation_id: string;
  id?: RequestId;
}
export interface MissionExtrasEvent extends ConversationEvent {
  type: "mission.extras.snapshot";
  conversation_id: string;
  id?: RequestId;
  extras: MissionExtrasSnapshot;
}
export interface ProcessSubscribeRequest extends ConversationRequest {
  type: "proc.subscribe";
  conversation_id: string;
  id?: RequestId;
  stream_id: string;
}
export interface ProcessUnsubscribeRequest extends ConversationRequest {
  type: "proc.unsubscribe";
  conversation_id: string;
  id?: RequestId;
  stream_id: string;
}
export interface ProcessStreamStatusEvent extends ConversationEvent {
  type: "proc.stream.status";
  conversation_id: string;
  id?: RequestId;
  stream_id: string;
  active: boolean;
}
export interface ProcessOutputEvent extends ConversationEvent {
  type: "proc.output";
  conversation_id: string;
  stream_id: string;
  proc_id: string;
  sequence: number;
  lines: string[];
  dropped: number;
  state: ProcessRow["state"];
  exit_code: number | null;
}
export interface MissionGetRequest extends ConversationRequest {
  type: "mission.get";
  conversation_id: string;
  id?: RequestId;
}
export interface MissionProjectionStep {
  title: string;
  detail: string | null;
  state: "done" | "running" | "pending" | "failed";
}
export interface MissionProjectionNode extends MissionProjectionStep {
  depth: number;
}
/** Estados de AgentMission (nexo/autonomy.py MissionStatus) mas `interrupted`, propio de la proyeccion. */
export const MISSION_PROJECTION_STATUSES = [
  "created", "understanding", "planning", "gathering_context", "executing", "patching", "validating", "repairing",
  "awaiting_approval", "completed", "partially_completed", "blocked", "failed", "cancelled", "interrupted",
] as const;
export type MissionProjectionStatus = (typeof MISSION_PROJECTION_STATUSES)[number];
export interface MissionProjection {
  mission_id: string;
  turn_id: string;
  job_id: string | null;
  goal: string;
  status: MissionProjectionStatus;
  phase: string;
  mode: string | null;
  active: boolean;
  started_at: string;
  updated_at: string;
  steps: MissionProjectionStep[];
  steps_done: number;
  step_limit: number | null;
  tree: MissionProjectionNode[];
  approvals_pending: number;
  approvals_auto: number | null;
  cloud_sends: number | null;
  files_modified: string[];
  tests_run: string[];
  worktree: string | null;
  summary: string | null;
  blocked_reason: string | null;
}
export interface MissionSnapshotEvent extends ConversationEvent {
  type: "mission.snapshot";
  conversation_id: string;
  id?: RequestId;
  mission: MissionProjection | null;
}
export interface ReviewGetRequest extends ConversationRequest {
  type: "review.get";
  conversation_id: string;
  id?: RequestId;
}
export interface ReviewWorktreeRemoveRequest extends ConversationRequest {
  type: "review.worktree.remove";
  conversation_id: string;
  id?: RequestId;
  target: string;
  approval_id?: string;
  confirmation_token?: string;
}
export interface ReviewWorktreeRemoval {
  target: string;
  name: string;
  path: string;
  command: string;
  status: "approval_required" | "removed" | "failed";
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
  returncode: number | null;
  stderr: string | null;
}
export interface ReviewWorktreeResultEvent extends ConversationEvent {
  type: "review.worktree.result";
  conversation_id: string;
  id?: RequestId;
  result: ReviewWorktreeRemoval;
}
export interface ReviewGitSummary {
  branch: string;
  staged: string[];
  unstaged: string[];
  untracked: string[];
  truncated: boolean;
  commits: string[];
}
export interface ReviewWorktree {
  path: string;
  head: string;
  branch: string;
  detached: boolean;
  bare: boolean;
  current: boolean;
  job_id: string | null;
  mission: string | null;
  job_status: string | null;
  cleanup: { status: string; reason: string; command: string } | null;
  changes: number | null;
  removable: boolean;
}
export interface ReviewConflict {
  id: string;
  state: string;
  conflict_type: string;
  blocked_job_id: string;
  conflicting_job_ids: string[];
  targets: string[];
  requested_mode: string;
  existing_mode: string;
  strategy: string;
  created_at: string;
}
export interface ReviewRestorePoint {
  patch_id: string;
  turn_id: string;
  created_at: string | null;
  risk_class: string | null;
  changed_paths: string[];
  rollback_available: boolean;
  rollback_status: string | null;
  diff: string | null;
  drifted_paths?: string[];
  subsequent_writer?: "unknown";
}
export interface ReviewSnapshot {
  project_root: string;
  git_available: boolean;
  reason: string | null;
  git: ReviewGitSummary | null;
  worktrees: ReviewWorktree[];
  worktrees_truncated: boolean;
  conflicts: ReviewConflict[];
  restore_points: ReviewRestorePoint[];
}
export interface ReviewSnapshotEvent extends ConversationEvent {
  type: "review.snapshot";
  conversation_id: string;
  id?: RequestId;
  review: ReviewSnapshot;
}

const REVIEW_TEXT_CAP = 600;
const isReviewText = (v: unknown, cap = REVIEW_TEXT_CAP): v is string => typeof v === "string" && v.length <= cap;
const isReviewTextOrNull = (v: unknown, cap = REVIEW_TEXT_CAP): boolean => v === null || isReviewText(v, cap);
const isReviewTextList = (v: unknown, max: number, cap = REVIEW_TEXT_CAP): v is string[] => Array.isArray(v) && v.length <= max && v.every((item) => isReviewText(item, cap));
const isPlainObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

const isCount = (v: unknown, max = 10_000_000): v is number => typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= max;
const STEP_STATES = ["done", "running", "pending", "failed"];
const isMissionStep = (v: unknown): boolean => isPlainObject(v) && isReviewText(v.title, 300) && isReviewTextOrNull(v.detail, 300) && STEP_STATES.includes(v.state as string);

const isUnitInterval = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1;
const listOf = (v: unknown, max: number, item: (row: Record<string, unknown>) => boolean): boolean =>
  Array.isArray(v) && v.length <= max && v.every((row) => isPlainObject(row) && item(row));

/** Valida `MemoryView` con los topes de nexo/bridge/handlers/memory.py. */
export function isMemoryView(value: unknown): value is MemoryView {
  if (!isPlainObject(value) || !isPlainObject(value.operational) || !isPlainObject(value.dream) || !isPlainObject(value.index)) return false;
  const { operational: o, dream: d, index: i } = value;
  return typeof o.available === "boolean"
    && listOf(o.failures, 30, (r) => isReviewText(r.module) && isReviewText(r.signature) && isReviewTextOrNull(r.fix) && isUnitInterval(r.confidence) && isCount(r.observations) && typeof r.stable === "boolean" && isReviewText(r.last_seen, 40))
    && listOf(o.repairs, 30, (r) => isReviewText(r.module) && isReviewText(r.change) && typeof r.tests_passed === "boolean" && isUnitInterval(r.confidence) && isCount(r.observations) && isReviewText(r.last_seen, 40))
    && listOf(o.preferences, 10, (r) => isReviewText(r.key, 40) && isReviewText(r.value, 200))
    && listOf(value.risk, 30, (r) => isReviewText(r.module) && isUnitInterval(r.score))
    && typeof d.available === "boolean" && typeof d.due === "boolean" && isReviewTextOrNull(d.last_dream_at, 40)
    && (d.seconds_until_due === null || isCount(d.seconds_until_due)) && (d.turns_until_due === null || isCount(d.turns_until_due)) && isReviewTextList(d.reasons, 5, 200)
    && typeof i.available === "boolean" && isCount(i.file_count) && isCount(i.chunk_count) && isReviewTextOrNull(i.updated_at, 40)
    && typeof i.truncated === "boolean" && typeof i.semantic_search === "boolean" && isReviewTextOrNull(i.embedding_backend, 60);
}

/** Valida `ObservabilityView` con los topes de nexo/bridge/handlers/observability.py. */
export function isObservabilityView(value: unknown): value is ObservabilityView {
  if (!isPlainObject(value) || !isPlainObject(value.activity_log) || !isPlainObject(value.metrics)) return false;
  const { activity_log: log, metrics: m } = value;
  return isReviewText(value.data_dir) && ["session", "persistent"].includes(String(value.provider_egress_scope))
    && typeof log.available === "boolean" && typeof log.truncated === "boolean"
    && listOf(log.lines, 200, (r) => isReviewText(r.at, 40) && isReviewText(r.level, 10) && isReviewText(r.message, 600))
    && listOf(value.egress, 100, (r) => (r.kind === "web" || r.kind === "provider") && isReviewTextOrNull(r.at, 40) && isReviewText(r.target) && isReviewText(r.event, 60) && isReviewTextOrNull(r.detail))
    && listOf(value.locks, 50, (r) => isReviewText(r.target) && isReviewText(r.owner_job_id, 80) && isReviewText(r.mode, 20) && isReviewText(r.state, 40) && isReviewTextOrNull(r.expires_at, 40) && typeof r.expired === "boolean" && !("lock_token" in r))
    && listOf(value.runs, 50, (r) => isReviewText(r.job_id, 64) && isReviewText(r.kind, 60) && isReviewText(r.objective) && isReviewText(r.status, 40) && isReviewTextOrNull(r.model, 120) && (r.tokens === null || isCount(r.tokens)) && isReviewText(r.created_at, 40) && isReviewText(r.updated_at, 40))
    && ["missions_total", "missions_completed", "missions_failed", "missions_blocked", "security_blocks", "estimated_tokens"].every((key) => isCount(m[key], Number.MAX_SAFE_INTEGER))
    && isUnitInterval(m.success_rate) && typeof m.average_duration_seconds === "number" && Number.isFinite(m.average_duration_seconds) && m.average_duration_seconds >= 0
    && listOf(m.models, 50, (r) => isReviewText(r.model, 120) && isCount(r.jobs));
}

const isTexts = (v: unknown, max = 20, cap = 120): v is string[] => isReviewTextList(v, max, cap);

/** Valida `LibraryView` con los topes de nexo/bridge/handlers/library.py. */
export function isLibraryView(value: unknown): value is LibraryView {
  if (!isPlainObject(value) || !isPlainObject(value.skills) || !isPlainObject(value.extras) || !isPlainObject(value.plugins) || !isPlainObject(value.mcp)) return false;
  const { skills, extras, plugins, mcp, hooks } = value;
  return isReviewText(value.project_root) && isCount(skills.invalid)
    && listOf(skills.entries, 60, (r) => isReviewText(r.id, 80) && isReviewText(r.name, 160) && isReviewText(r.version, 40) && isReviewText(r.description, 400) && isReviewText(r.source, 40)
      && isReviewText(r.status, 40) && isReviewTextOrNull(r.reason) && typeof r.enabled === "boolean" && isReviewTextOrNull(r.digest_sha256, 64) && isTexts(r.tools) && isReviewText(r.trust_level, 40) && isTexts(r.allowed_modes, 10, 20))
    && listOf(extras.installed, 60, (r) => isReviewText(r.id, 80) && isReviewText(r.name, 160) && isReviewText(r.version, 40) && isReviewText(r.status, 40) && isReviewText(r.path) && isReviewTextOrNull(r.tree_sha256, 64))
    && listOf(extras.catalog, 20, (r) => isReviewText(r.id, 80) && isReviewText(r.name, 160) && isReviewText(r.description, 400) && isReviewText(r.size, 40) && isTexts(r.platforms, 10, 20)
      && isReviewText(r.integrity, 200) && isReviewText(r.installation, 200) && typeof r.installed === "boolean")
    && listOf(plugins.entries, 60, (r) => isReviewText(r.id, 120) && isReviewText(r.name, 160) && isReviewText(r.version, 40) && isReviewText(r.description, 400) && isReviewText(r.status, 60)
      && isReviewTextOrNull(r.reason) && isReviewTextOrNull(r.digest_sha256, 64) && isTexts(r.commands) && isReviewText(r.source, 40) && isReviewText(r.path))
    && typeof plugins.allowlist_active === "boolean" && typeof plugins.workspace_plugins_enabled === "boolean"
    && (hooks === undefined || (isPlainObject(hooks) && typeof hooks.truncated === "boolean" && isReviewTextOrNull(hooks.error, 300)
      && listOf(hooks.entries, 60, (r) => isReviewText(r.id, 64) && isReviewText(r.origin, 60) && isReviewText(r.phase, 40)
        && isReviewText(r.status, 40) && (r.digest_sha256 === null || (typeof r.digest_sha256 === "string" && /^[a-f0-9]{64}$/.test(r.digest_sha256)))
        && isReviewText(r.authorization, 40) && typeof r.approved === "boolean" && isReviewText(r.on_failure, 12)
        && isReviewText(r.last_status, 40) && isReviewText(r.last_reason, 160) && isReviewText(r.last_output, 300) && isReviewText(r.last_run_at, 40))))
    && isReviewText(mcp.protocol_version, 20) && isReviewText(mcp.command, 2000) && isReviewTextOrNull(mcp.pending_error, 200)
    && listOf(mcp.tools, 60, (r) => isReviewText(r.name, 80) && isReviewText(r.description) && isReviewText(r.risk_class, 60) && typeof r.requires_approval === "boolean")
    && listOf(mcp.pending_approvals, 60, (r) => isReviewText(r.approval_id, 80) && isReviewText(r.tool, 80) && isReviewText(r.risk_class, 60))
    && (mcp.outgoing === undefined || isOutgoingMcpView(mcp.outgoing));
}

export function isOutgoingMcpView(v: unknown): v is NonNullable<LibraryView["mcp"]["outgoing"]> {
  return isPlainObject(v) && isReviewText(v.config_path, 600) && isReviewTextOrNull(v.error, 300)
    && listOf(v.servers, 128, (r) => typeof r.name === "string" && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(r.name)
      && typeof r.disabled === "boolean" && typeof r.connected === "boolean" && isReviewText(r.command, 600)
      && (r.config_digest === null || (typeof r.config_digest === "string" && /^[a-f0-9]{64}$/.test(r.config_digest)))
      && isCount(r.tool_count, 10000) && Array.isArray(r.tools) && r.tools.length <= 60
      && r.tools.every((name) => typeof name === "string" && /^mcp_[A-Za-z0-9_]{1,156}$/.test(name)));
}

/** Valida `IsolationView` con los topes de nexo/bridge/handlers/isolation.py. */
export function isIsolationView(value: unknown): value is IsolationView {
  if (!isPlainObject(value) || !isPlainObject(value.preferences) || !isPlainObject(value.status)) return false;
  const { preferences: p, status: s } = value;
  return isSandboxMode(p.mode) && (SANDBOX_PROVIDERS as readonly unknown[]).includes(p.provider) && isSandboxSession(p.session)
    && isReviewText(p.image, 200) && isReviewText(p.memory, 20) && isReviewText(p.cpus, 20) && isCount(p.pids_limit, 32768) && typeof p.host_on_approval === "boolean"
    && isReviewText(s.kind, 40) && isReviewText(s.provider, 40) && ["available", "real", "can_execute", "wrapper_ready"].every((key) => typeof s[key] === "boolean")
    && isReviewTextOrNull(s.reason, 300) && isReviewTextOrNull(s.risk_profile, 60)
    && typeof value.restart_required === "boolean"
    && (value.confirmation === undefined || isSettingsConfirmation(value.confirmation))
    && Array.isArray(value.env_locked) && value.env_locked.length <= 16 && value.env_locked.every((name) => isReviewText(name, 40));
}

export function pickIsolationView(v: IsolationView): IsolationView {
  const p = v.preferences, s = v.status;
  return {
    preferences: { mode: p.mode, provider: p.provider, image: p.image, memory: p.memory, cpus: p.cpus, pids_limit: p.pids_limit, session: p.session, host_on_approval: p.host_on_approval },
    status: { kind: s.kind, provider: s.provider, available: s.available, real: s.real, can_execute: s.can_execute, wrapper_ready: s.wrapper_ready, reason: s.reason, risk_profile: s.risk_profile },
    restart_required: v.restart_required,
    env_locked: [...v.env_locked],
    ...(v.confirmation ? { confirmation: { approval_id: v.confirmation.approval_id, confirmation_token: v.confirmation.confirmation_token } } : {}),
  };
}

export function isDiagnosticsCheck(value: unknown): value is DiagnosticsCheck {
  return isPlainObject(value) && isReviewText(value.name, 120) && isReviewText(value.status, 20) && isReviewText(value.message, 500) && isReviewTextOrNull(value.detail, 800) && typeof value.optional === "boolean";
}

/** Valida `DiagnosticsView` con los topes de nexo/bridge/handlers/diagnostics.py. */
export function isDiagnosticsView(value: unknown): value is DiagnosticsView {
  if (!isPlainObject(value) || !isPlainObject(value.license) || !isPlainObject(value.isolation) || !isPlainObject(value.api) || !isPlainObject(value.updates)) return false;
  const { license: l, isolation: i, api: a, updates: u } = value;
  return isReviewText(value.nexo_version, 40) && isReviewText(value.protocol_version, 20) && isReviewText(value.project_root) && isReviewText(value.data_dir)
    && isReviewText(l.edition, 40) && isReviewText(l.status, 40) && isReviewText(l.source, 60) && isReviewTextOrNull(l.expires_at, 40) && typeof l.degraded_to_free === "boolean" && isReviewTextOrNull(l.enforcement, 40)
    && typeof i.available === "boolean" && isReviewText(i.kind, 40) && isReviewText(i.provider, 40) && typeof i.real === "boolean" && isReviewTextOrNull(i.reason) && isReviewTextOrNull(i.risk_profile, 60)
    && a.host === "127.0.0.1" && isCount(a.port, 65535) && typeof a.listening === "boolean"
    && isReviewText(u.current_version, 40) && typeof u.check_available === "boolean";
}

export function isDiagnosticsReport(value: unknown): value is DiagnosticsReport {
  return isPlainObject(value) && (value.kind === "doctor" || value.kind === "product") && isReviewText(value.status, 20)
    && Array.isArray(value.checks) && value.checks.length <= 80 && value.checks.every(isDiagnosticsCheck)
    && isReviewTextOrNull(value.json_path) && isReviewTextOrNull(value.markdown_path);
}

/** Copias de solo los campos del contrato (descartan claves ajenas del wire). */
export function pickLibraryView(v: LibraryView): LibraryView {
  return {
    project_root: v.project_root,
    skills: { invalid: v.skills.invalid, entries: v.skills.entries.map((r) => ({ id: r.id, name: r.name, version: r.version, description: r.description, source: r.source, status: r.status,
      reason: r.reason, enabled: r.enabled, digest_sha256: r.digest_sha256, tools: [...r.tools], trust_level: r.trust_level, allowed_modes: [...r.allowed_modes] })) },
    extras: {
      installed: v.extras.installed.map((r) => ({ id: r.id, name: r.name, version: r.version, status: r.status, path: r.path, tree_sha256: r.tree_sha256 })),
      catalog: v.extras.catalog.map((r) => ({ id: r.id, name: r.name, description: r.description, size: r.size, platforms: [...r.platforms], integrity: r.integrity, installation: r.installation, installed: r.installed })),
    },
    plugins: { allowlist_active: v.plugins.allowlist_active, workspace_plugins_enabled: v.plugins.workspace_plugins_enabled,
      entries: v.plugins.entries.map((r) => ({ id: r.id, name: r.name, version: r.version, description: r.description, status: r.status, reason: r.reason, digest_sha256: r.digest_sha256, commands: [...r.commands], source: r.source, path: r.path })) },
    ...(v.hooks ? { hooks: { truncated: v.hooks.truncated, error: v.hooks.error,
      entries: v.hooks.entries.map((r) => ({ id: r.id, origin: r.origin, phase: r.phase, status: r.status, digest_sha256: r.digest_sha256,
        authorization: r.authorization, approved: r.approved, on_failure: r.on_failure, last_status: r.last_status,
        last_reason: r.last_reason, last_output: r.last_output, last_run_at: r.last_run_at })) } } : {}),
    mcp: { protocol_version: v.mcp.protocol_version, command: v.mcp.command, pending_error: v.mcp.pending_error,
      ...(v.mcp.outgoing ? { outgoing: { config_path: v.mcp.outgoing.config_path, error: v.mcp.outgoing.error,
        servers: v.mcp.outgoing.servers.map((r) => ({ name: r.name, disabled: r.disabled, connected: r.connected, command: r.command, config_digest: r.config_digest, tools: [...r.tools], tool_count: r.tool_count })) } } : {}),
      tools: v.mcp.tools.map((r) => ({ name: r.name, description: r.description, risk_class: r.risk_class, requires_approval: r.requires_approval })),
      pending_approvals: v.mcp.pending_approvals.map((r) => ({ approval_id: r.approval_id, tool: r.tool, risk_class: r.risk_class })) },
  };
}

export function pickDiagnosticsView(v: DiagnosticsView): DiagnosticsView {
  const l = v.license, i = v.isolation;
  return { nexo_version: v.nexo_version, protocol_version: v.protocol_version, project_root: v.project_root, data_dir: v.data_dir,
    license: { edition: l.edition, status: l.status, source: l.source, expires_at: l.expires_at, degraded_to_free: l.degraded_to_free, enforcement: l.enforcement },
    isolation: { available: i.available, kind: i.kind, provider: i.provider, real: i.real, reason: i.reason, risk_profile: i.risk_profile },
    api: { host: v.api.host, port: v.api.port, listening: v.api.listening }, updates: { current_version: v.updates.current_version, check_available: v.updates.check_available } };
}

export function pickDiagnosticsCheck(c: DiagnosticsCheck): DiagnosticsCheck {
  return { name: c.name, status: c.status, message: c.message, detail: c.detail, optional: c.optional };
}

export function pickDiagnosticsReport(r: DiagnosticsReport): DiagnosticsReport {
  return { kind: r.kind, status: r.status, checks: r.checks.map(pickDiagnosticsCheck), json_path: r.json_path, markdown_path: r.markdown_path };
}

/** Copia profunda solo de los campos del contrato (descarta extras del wire). */
export function pickMemoryView(v: MemoryView): MemoryView {
  const o = v.operational, d = v.dream, i = v.index;
  return {
    operational: { available: o.available,
      failures: o.failures.map((r) => ({ module: r.module, signature: r.signature, fix: r.fix, confidence: r.confidence, observations: r.observations, stable: r.stable, last_seen: r.last_seen })),
      repairs: o.repairs.map((r) => ({ module: r.module, change: r.change, tests_passed: r.tests_passed, confidence: r.confidence, observations: r.observations, last_seen: r.last_seen })),
      preferences: o.preferences.map((r) => ({ key: r.key, value: r.value })) },
    risk: v.risk.map((r) => ({ module: r.module, score: r.score })),
    dream: { available: d.available, due: d.due, last_dream_at: d.last_dream_at, seconds_until_due: d.seconds_until_due, turns_until_due: d.turns_until_due, reasons: [...d.reasons] },
    index: { available: i.available, file_count: i.file_count, chunk_count: i.chunk_count, updated_at: i.updated_at, truncated: i.truncated, semantic_search: i.semantic_search, embedding_backend: i.embedding_backend },
  };
}

export function pickObservabilityView(v: ObservabilityView): ObservabilityView {
  const m = v.metrics;
  return {
    data_dir: v.data_dir,
    activity_log: { available: v.activity_log.available, truncated: v.activity_log.truncated, lines: v.activity_log.lines.map((r) => ({ at: r.at, level: r.level, message: r.message })) },
    egress: v.egress.map((r) => ({ kind: r.kind, at: r.at, target: r.target, event: r.event, detail: r.detail })),
    provider_egress_scope: v.provider_egress_scope,
    locks: v.locks.map((r) => ({ target: r.target, owner_job_id: r.owner_job_id, mode: r.mode, state: r.state, expires_at: r.expires_at, expired: r.expired })),
    runs: v.runs.map((r) => ({ job_id: r.job_id, kind: r.kind, objective: r.objective, status: r.status, model: r.model, tokens: r.tokens, created_at: r.created_at, updated_at: r.updated_at })),
    metrics: { missions_total: m.missions_total, missions_completed: m.missions_completed, missions_failed: m.missions_failed, missions_blocked: m.missions_blocked,
      security_blocks: m.security_blocks, estimated_tokens: m.estimated_tokens, success_rate: m.success_rate, average_duration_seconds: m.average_duration_seconds,
      models: m.models.map((r) => ({ model: r.model, jobs: r.jobs })) },
  };
}

/** Valida la proyeccion de mision con los topes de nexo/bridge/mission_projection.py. */
export function isMissionCatalog(value: unknown): value is MissionCatalog {
  if (!isPlainObject(value) || !Array.isArray(value.missions) || value.missions.length > 50 || typeof value.truncated !== "boolean") return false;
  return (value.next_offset === null || isCount(value.next_offset, 10000)) && value.missions.every((row) =>
    isPlainObject(row) && typeof row.conversation_id === "string" && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(row.conversation_id)
    && isReviewText(row.conversation_title, 160) && typeof row.mission_id === "string" && /^mission_[0-9a-f]{12}$/.test(row.mission_id)
    && isReviewText(row.goal, 500) && (MISSION_PROJECTION_STATUSES as readonly unknown[]).includes(row.status)
    && typeof row.archived === "boolean" && typeof row.active === "boolean" && isReviewText(row.updated_at, 40));
}
export function pickMissionCatalog(value: MissionCatalog): MissionCatalog {
  return { missions: value.missions.map((row) => ({ conversation_id: row.conversation_id, conversation_title: row.conversation_title,
    archived: row.archived, mission_id: row.mission_id, goal: row.goal, status: row.status, updated_at: row.updated_at, active: row.active })),
    next_offset: value.next_offset, truncated: value.truncated };
}
export function isMissionReport(value: unknown): value is MissionReport {
  return isPlainObject(value) && typeof value.filename === "string" && /^nexo-mission-mission_[0-9a-f]{12}\.md$/.test(value.filename)
    && isReviewText(value.content, 48100) && typeof value.truncated === "boolean";
}
export function pickMissionReport(value: MissionReport): MissionReport {
  return { filename: value.filename, content: value.content, truncated: value.truncated };
}
export function isMissionProjection(value: unknown): value is MissionProjection {
  if (!isPlainObject(value)) return false;
  return isReviewText(value.mission_id, 64) && /^mission_[0-9a-f]{12}$/.test(value.mission_id as string) && isReviewText(value.turn_id, 120)
    && isReviewTextOrNull(value.job_id, 64) && isReviewText(value.goal, 600)
    && (MISSION_PROJECTION_STATUSES as readonly string[]).includes(value.status as string) && isReviewText(value.phase, 40) && isReviewTextOrNull(value.mode, 40)
    && typeof value.active === "boolean" && isReviewText(value.started_at, 40) && isReviewText(value.updated_at, 40)
    && Array.isArray(value.steps) && value.steps.length <= 50 && value.steps.every(isMissionStep)
    && isCount(value.steps_done, 50) && (value.step_limit === null || (isCount(value.step_limit) && value.step_limit > 0))
    && Array.isArray(value.tree) && value.tree.length <= 200 && value.tree.every((node) => isMissionStep(node) && isCount((node as Record<string, unknown>).depth, 8))
    && isCount(value.approvals_pending) && (value.approvals_auto === null || isCount(value.approvals_auto)) && (value.cloud_sends === null || isCount(value.cloud_sends))
    && isReviewTextList(value.files_modified, 50) && isReviewTextList(value.tests_run, 20)
    && isReviewTextOrNull(value.worktree, 300) && isReviewTextOrNull(value.summary, 1200) && isReviewTextOrNull(value.blocked_reason, 300);
}

/** Copia solo los campos del contrato de una proyeccion ya validada. */
export function pickMissionProjection(m: MissionProjection): MissionProjection {
  const step = (s: MissionProjectionStep): MissionProjectionStep => ({ title: s.title, detail: s.detail, state: s.state });
  return {
    mission_id: m.mission_id, turn_id: m.turn_id, job_id: m.job_id, goal: m.goal, status: m.status, phase: m.phase, mode: m.mode, active: m.active,
    started_at: m.started_at, updated_at: m.updated_at, steps: m.steps.map(step), steps_done: m.steps_done, step_limit: m.step_limit,
    tree: m.tree.map((node) => ({ ...step(node), depth: node.depth })), approvals_pending: m.approvals_pending, approvals_auto: m.approvals_auto,
    cloud_sends: m.cloud_sends, files_modified: [...m.files_modified], tests_run: [...m.tests_run], worktree: m.worktree, summary: m.summary, blocked_reason: m.blocked_reason,
  };
}

/** Valida el snapshot de Revision con los mismos topes que impone el bridge (handlers/review.py). */
export function isReviewSnapshot(value: unknown): value is ReviewSnapshot {
  if (!isPlainObject(value)) return false;
  const git = value.git;
  const gitOk = git === null || (isPlainObject(git) && isReviewText(git.branch, 240) && isReviewTextList(git.staged, 50) && isReviewTextList(git.unstaged, 50)
    && isReviewTextList(git.untracked, 50) && typeof git.truncated === "boolean" && isReviewTextList(git.commits, 10, 300));
  const worktreeOk = (row: unknown): boolean => isPlainObject(row) && isReviewText(row.path) && isReviewText(row.head, 120) && isReviewText(row.branch, 240)
    && ["detached", "bare", "current", "removable"].every((key) => typeof row[key] === "boolean")
    && isReviewTextOrNull(row.job_id, 80) && isReviewTextOrNull(row.mission, 240) && isReviewTextOrNull(row.job_status, 40)
    && (row.cleanup === null || (isPlainObject(row.cleanup) && isReviewText(row.cleanup.status, 80) && isReviewText(row.cleanup.reason, 240) && isReviewText(row.cleanup.command)))
    && (row.changes === null || (typeof row.changes === "number" && Number.isInteger(row.changes) && row.changes >= 0));
  const conflictOk = (row: unknown): boolean => isPlainObject(row) && isReviewText(row.id, 120) && isReviewText(row.state, 40) && isReviewText(row.conflict_type, 80)
    && isReviewText(row.blocked_job_id, 80) && isReviewTextList(row.conflicting_job_ids, 10, 80) && isReviewTextList(row.targets, 20)
    && isReviewText(row.requested_mode, 20) && isReviewText(row.existing_mode, 20) && isReviewText(row.strategy, 40) && isReviewText(row.created_at, 40);
  const pointOk = (row: unknown): boolean => isPlainObject(row) && isReviewText(row.patch_id, 120) && row.patch_id !== "" && isReviewText(row.turn_id, 120)
    && isReviewTextOrNull(row.created_at, 40) && isReviewTextOrNull(row.risk_class, 80) && isReviewTextList(row.changed_paths, 100)
    && typeof row.rollback_available === "boolean" && isReviewTextOrNull(row.rollback_status, 40)
    && (row.diff === null || (typeof row.diff === "string" && row.diff.length <= 200_000))
    && (row.drifted_paths === undefined
      ? row.subsequent_writer === undefined
      : isReviewTextList(row.drifted_paths, 100) && row.subsequent_writer === "unknown");
  return isReviewText(value.project_root) && typeof value.git_available === "boolean" && isReviewTextOrNull(value.reason, 300) && gitOk
    && value.git_available === (git !== null)
    && Array.isArray(value.worktrees) && value.worktrees.length <= 50 && value.worktrees.every(worktreeOk) && typeof value.worktrees_truncated === "boolean"
    && Array.isArray(value.conflicts) && value.conflicts.length <= 50 && value.conflicts.every(conflictOk)
    && Array.isArray(value.restore_points) && value.restore_points.length <= 64 && value.restore_points.every(pointOk);
}

/** Valida el resultado de `review.worktree.remove`; un grant solo viaja con `approval_required`. */
export function isReviewWorktreeRemoval(value: unknown): value is ReviewWorktreeRemoval {
  if (!isPlainObject(value)) return false;
  const pending = value.status === "approval_required";
  return isReviewText(value.target) && value.target !== "" && isReviewText(value.name, 160) && isReviewText(value.path) && isReviewText(value.command)
    && (pending || value.status === "removed" || value.status === "failed")
    && (pending ? isReviewText(value.approval_id, 200) && value.approval_id !== "" && isReviewText(value.confirmation_token, 200) && value.confirmation_token !== "" && isReviewText(value.expires_at, 40)
      : value.approval_id === null && value.confirmation_token === null && value.expires_at === null)
    && (pending ? value.returncode === null && value.stderr === null
      : typeof value.returncode === "number" && Number.isInteger(value.returncode) && isReviewText(value.stderr, 2000))
    && (value.status !== "removed" || value.returncode === 0);
}

/** Copia solo los campos del contrato de un snapshot ya validado (descarta extras del wire). */
export function pickReviewSnapshot(review: ReviewSnapshot): ReviewSnapshot {
  const git = review.git;
  return {
    project_root: review.project_root, git_available: review.git_available, reason: review.reason,
    git: git === null ? null : { branch: git.branch, staged: [...git.staged], unstaged: [...git.unstaged], untracked: [...git.untracked], truncated: git.truncated, commits: [...git.commits] },
    worktrees: review.worktrees.map((w) => ({ path: w.path, head: w.head, branch: w.branch, detached: w.detached, bare: w.bare, current: w.current, job_id: w.job_id, mission: w.mission, job_status: w.job_status,
      cleanup: w.cleanup === null ? null : { status: w.cleanup.status, reason: w.cleanup.reason, command: w.cleanup.command }, changes: w.changes, removable: w.removable })),
    worktrees_truncated: review.worktrees_truncated,
    conflicts: review.conflicts.map((c) => ({ id: c.id, state: c.state, conflict_type: c.conflict_type, blocked_job_id: c.blocked_job_id, conflicting_job_ids: [...c.conflicting_job_ids], targets: [...c.targets],
      requested_mode: c.requested_mode, existing_mode: c.existing_mode, strategy: c.strategy, created_at: c.created_at })),
    restore_points: review.restore_points.map((p) => ({ patch_id: p.patch_id, turn_id: p.turn_id, created_at: p.created_at, risk_class: p.risk_class, changed_paths: [...p.changed_paths],
      rollback_available: p.rollback_available, rollback_status: p.rollback_status, diff: p.diff,
      ...(p.drifted_paths ? { drifted_paths: [...p.drifted_paths], subsequent_writer: p.subsequent_writer } : {}),
    })),
  };
}
export interface ModeSetRequest extends ConversationRequest {
  type: "mode.set";
  conversation_id: string;
  id?: RequestId;
  control: TurnModeControl;
  mode?: TurnMode;
}
export interface ModeChangedEvent extends ConversationEvent {
  type: "mode.changed";
  conversation_id: string;
  id?: RequestId;
  mode: TurnModeState;
}
export interface TurnRoutingEvent extends ConversationEvent {
  type: "turn.routing";
  conversation_id: string;
  turn_id: string;
  requested_model_id: string;
  effective_model_id: string;
  fallback_chain: string[];
  reasons: string[];
  cloud_used: boolean;
  cloud_status: CloudRoutingStatus;
  pinned_mode: TurnMode | null;
  effective_mode: TurnMode;
  mode_observed: boolean;
  data_sent: CloudDataCategory[];
  call_count: number;
  truncated: boolean;
}
export type BridgeEvent = MissionCancelResultEvent | MissionResumeResultEvent | MemoryActionResultEvent | ModelActionResultEvent | ReleaseChannelResultEvent | ProcessOutputEvent | ProcessStreamStatusEvent | MissionExtrasEvent | GraphEvent | ModeChangedEvent | CloudPolicyChangedEvent | IsolationChangedEvent | TurnRoutingEvent | ReviewSnapshotEvent | ReviewWorktreeResultEvent | MissionSnapshotEvent | MissionCatalogEvent | MissionReportEvent | MemorySnapshotEvent | ObservabilitySnapshotEvent
  | LibrarySnapshotEvent | DiagnosticsSnapshotEvent | DiagnosticsProgressEvent | DiagnosticsReportEvent | DiagnosticsActionResultEvent | LibraryActionResultEvent
  | ReadyEvent
  | AckEvent
  | BusyEvent
  | TurnStartEvent
  | PhaseEvent
  | DraftResetEvent
  | TokenEvent
  | ApprovalEvent
  | MessageEvent
  | TurnEndEvent
  | TurnDetailsEvent
  | TurnOutcomeEvent
  | ApprovalListResultEvent
  | ApprovalActionResultEvent
  | ApprovalGetResultEvent
  | ErrorEvent
  | StatusEvent
  | RuntimeStatusEvent
  | QueuedPositionEvent
  | ConversationCatalogEvent
  | ConversationChangedEvent
  | ConversationDeletedEvent
  | ConversationScopeEvent
  | ConversationHistoryEvent
  | ConversationHistoryPageEvent
  | AttachmentStagedEvent
  | AttachmentProgressEvent
  | AttachmentRemovedEvent
  | AttachmentThumbnailEvent
  | AttachmentOpenedEvent
  | AttachmentRevealedEvent
  | AttachmentExtractionResultEvent
  | ModelsEvent
  | ModelChangedEvent
  | EffortChangedEvent
  | CommandsEvent
  | CredentialsEvent
  | CredentialChangedEvent
  | ParallelismChangedEvent
  | PermissionWarningEvent
  | PermissionChangeEvent
  | ToolResultEvent
  | ActivityEvent
  | LogEvent;

export type EventType =
  | "proc.output" | "proc.stream.status"
  | "conversation.history.page"
  | "mode.changed"
  | "cloud.policy.changed"
  | "isolation.changed"
  | "review.snapshot" | "review.worktree.result"
  | "mission.snapshot" | "mission.catalog" | "mission.report" | "mission.extras.snapshot" | "memory.snapshot" | "observability.snapshot"
  | "mission.cancel.result"
  | "mission.resume.result"
  | "memory.action.result"
  | "model.action.result"
  | "release.channel.result"
  | "library.snapshot" | "diagnostics.snapshot" | "diagnostics.progress" | "diagnostics.report" | "diagnostics.action.result" | "library.action.result"
  | "turn.routing"
  | "graph.snapshot" | "graph.progress" | "graph.impact.result" | "graph.subgraph.result" | "graph.answer"
  | "ready" | "ack" | "busy" | "turn.start" | "phase" | "draft.reset" | "token" | "approval"
  | "message" | "turn.end" | "turn.outcome" | "turn.details" | "approval.list.result" | "approval.get.result" | "approval.action.result" | "error" | "status" | "runtime.status" | "queued_position"
  | "conversation.catalog" | "conversation.changed" | "conversation.deleted" | "conversation.scope" | "conversation.history"
  | "attachment.progress" | "attachment.staged" | "attachment.removed" | "attachment.thumbnail.result"
  | "attachment.opened" | "attachment.revealed" | "attachment.extraction.result"
  | "model.catalog" | "model.changed" | "effort.changed" | "commands.catalog" | "credentials.catalog" | "credential.changed" | "parallelism.changed"
  | "permission.warning" | "permission.change" | "tool.result" | "activity" | "log";

export const REQUEST_TYPES = ["hello", "chat", "approve", "reject", "cancel", "status", "conversation.list", "conversation.create", "conversation.activate", "conversation.get", "conversation.rename", "conversation.archive", "conversation.restore", "conversation.delete", "attachment.stage", "attachment.remove", "attachment.cancel", "attachment.thumbnail", "attachment.open", "attachment.reveal", "attachment.extraction", "model.list", "model.set", "effort.set", "commands.list", "credentials.list", "credentials.set", "credentials.delete", "parallelism.set", "permission.set", "working_directory.add", "project.open", "tool.run", "search.cancel", "shutdown"] as const satisfies readonly RequestType[];
export const FEATURE_REQUEST_TYPES = ["approval.action", "mission.cancel", "mission.resume", "recovery.decide", "memory.action", "model.action", "release.channel", "proc.subscribe", "proc.unsubscribe", "mission.subagents.get", "proc.list", "patch.list", "conversation.history.get", "approval.list", "approval.get", "graph.get", "graph.rebuild", "graph.impact", "graph.subgraph", "graph.ask", "mode.get", "mode.set", "cloud.policy.get", "cloud.policy.set", "isolation.get", "isolation.set", "attachment.extraction.update", "review.get", "review.worktree.remove", "mission.get", "mission.list", "mission.report.get", "memory.get", "observability.get", "library.get", "library.skill.set", "diagnostics.get", "diagnostics.run", "diagnostics.action", "library.action.prepare", "library.action.commit"] as const satisfies readonly RequestType[];
export const CORE_EVENT_TYPES = ["ready", "ack", "busy", "turn.start", "phase", "draft.reset", "token", "approval", "message", "turn.end", "error", "status", "runtime.status", "queued_position", "conversation.catalog", "conversation.changed", "conversation.deleted", "conversation.scope", "conversation.history", "attachment.progress", "attachment.staged", "attachment.removed", "attachment.thumbnail.result", "attachment.opened", "attachment.revealed", "attachment.extraction.result", "model.catalog", "model.changed", "effort.changed", "commands.catalog", "credentials.catalog", "credential.changed", "parallelism.changed", "permission.warning", "permission.change", "tool.result", "activity", "log"] as const satisfies readonly EventType[];
export const EVENT_TYPES = [...CORE_EVENT_TYPES, "approval.action.result", "mission.cancel.result", "mission.resume.result", "memory.action.result", "model.action.result", "release.channel.result", "proc.output", "proc.stream.status", "mission.extras.snapshot", "conversation.history.page", "turn.outcome", "turn.details", "approval.list.result", "approval.get.result", "graph.snapshot", "graph.progress", "graph.impact.result", "graph.subgraph.result", "graph.answer", "mode.changed", "cloud.policy.changed", "isolation.changed", "turn.routing", "review.snapshot", "review.worktree.result", "mission.snapshot", "mission.catalog", "mission.report", "memory.snapshot", "observability.snapshot", "library.snapshot", "diagnostics.snapshot", "diagnostics.progress", "diagnostics.report", "diagnostics.action.result", "library.action.result"] as const satisfies readonly EventType[];
const REQUEST_TYPES_EXHAUSTIVE: Exclude<RequestType, typeof REQUEST_TYPES[number] | typeof FEATURE_REQUEST_TYPES[number]> extends never ? true : never = true;
const EVENT_TYPES_EXHAUSTIVE: Exclude<EventType, typeof EVENT_TYPES[number]> extends never ? true : never = true;
void REQUEST_TYPES_EXHAUSTIVE; void EVENT_TYPES_EXHAUSTIVE;

export function normalizeConfirmationToken(value: string): string {
  return value.trim().split(/\s+/).join(" ").toLowerCase();
}

export function matchesStrictToken(provided: string, expected: string): boolean {
  const normalizedExpected = normalizeConfirmationToken(expected);
  return normalizedExpected.length > 0 && normalizeConfirmationToken(provided) === normalizedExpected;
}

export function isRuntimeStatus(value: unknown): value is RuntimeStatus {
  return (
    value === "idle" ||
    value === "queued" ||
    value === "running" ||
    value === "awaiting_approval" ||
    value === "failed" ||
    value === "interrupted"
  );
}

export function isReasoningEffort(value: unknown): value is ReasoningEffort {
  return value === "none" || value === "low" || value === "medium" || value === "high" || value === "xhigh";
}


export type DiagnosticsOperation = "license.import" | "license.clear" | "update.list" | "update.check" | "update.apply" | "update.rollback";
export interface DiagnosticsActionRequest extends ConversationRequest {
  type: "diagnostics.action";
  conversation_id: string;
  id?: RequestId;
  operation: DiagnosticsOperation;
  license?: string;
  package_id?: string;
  version?: string;
  approval_id?: string;
  confirmation_token?: string;
}
export interface DiagnosticsUpdateCheck {
  product: string; version: string; channel: string; archive_sha256: string; signature_status: string; compatible: boolean;
}
export interface DiagnosticsActionResult {
  operation: DiagnosticsOperation;
  status: "ok" | "verified" | "approval_required" | "unavailable" | "imported" | "cleared" | "applied" | "rolled_back";
  reason: string | null;
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
  update: DiagnosticsUpdateCheck | null;
  packages: Array<{ id: string; version: string; channel: string; signature_status: string }>;
  rollback_versions: string[];
  apply_available: boolean;
  inbox: string | null;
}
export interface DiagnosticsActionResultEvent extends ConversationEvent {
  type: "diagnostics.action.result";
  conversation_id: string;
  id?: RequestId;
  result: DiagnosticsActionResult;
}
export const DIAGNOSTICS_OPERATIONS: readonly DiagnosticsOperation[] = ["license.import", "license.clear", "update.list", "update.check", "update.apply", "update.rollback"];
export function isDiagnosticsActionResult(v: unknown): v is DiagnosticsActionResult {
  if (!isPlainObject(v) || !DIAGNOSTICS_OPERATIONS.includes(v.operation as DiagnosticsOperation)
    || !["ok", "verified", "approval_required", "unavailable", "imported", "cleared", "applied", "rolled_back"].includes(String(v.status))
    || !isReviewTextOrNull(v.reason, 120) || !isReviewTextOrNull(v.approval_id, 120) || !isReviewTextOrNull(v.confirmation_token, 80)
    || !isReviewTextOrNull(v.expires_at, 80) || !isReviewTextOrNull(v.inbox, 600) || typeof v.apply_available !== "boolean"
    || !listOf(v.packages, 30, (p) => isReviewText(p.id, 80) && isReviewText(p.version, 40) && isReviewText(p.channel, 40) && isReviewText(p.signature_status, 40))
    || !Array.isArray(v.rollback_versions) || v.rollback_versions.length > 30 || !v.rollback_versions.every((x) => isReviewText(x, 40))) return false;
  if (v.status === "approval_required" ? !v.approval_id || !v.confirmation_token || !v.expires_at : v.approval_id !== null || v.confirmation_token !== null || v.expires_at !== null) return false;
  return v.update === null || (isPlainObject(v.update) && isReviewText(v.update.product, 64) && isReviewText(v.update.version, 40)
    && isReviewText(v.update.channel, 40) && typeof v.update.archive_sha256 === "string" && /^[a-f0-9]{64}$/.test(v.update.archive_sha256)
    && isReviewText(v.update.signature_status, 40) && typeof v.update.compatible === "boolean");
}
export function pickDiagnosticsActionResult(v: DiagnosticsActionResult): DiagnosticsActionResult {
  return { operation: v.operation, status: v.status, reason: v.reason, approval_id: v.approval_id, confirmation_token: v.confirmation_token, expires_at: v.expires_at,
    update: v.update ? { product: v.update.product, version: v.update.version, channel: v.update.channel, archive_sha256: v.update.archive_sha256, signature_status: v.update.signature_status, compatible: v.update.compatible } : null,
    packages: v.packages.map((p) => ({ id: p.id, version: p.version, channel: p.channel, signature_status: p.signature_status })), rollback_versions: [...v.rollback_versions], apply_available: v.apply_available, inbox: v.inbox };
}

/** Biblioteca (library_actions): instalar/retirar paquetes locales del proyecto con aprobacion de un uso. */
export type PackageAction = "install_extra" | "install_skill" | "remove_extra" | "remove_skill" | "install_plugin" | "remove_plugin" | "enable_plugin" | "disable_plugin";
export const PACKAGE_ACTIONS: readonly PackageAction[] = ["install_extra", "install_skill", "remove_extra", "remove_skill", "install_plugin", "remove_plugin", "enable_plugin", "disable_plugin"];
/** `archive_path` solo lo rellena el proceso principal tras el dialogo nativo; el renderer nunca envia rutas. */
export interface LibraryActionPrepareRequest extends ConversationRequest {
  type: "library.action.prepare";
  conversation_id: string;
  id?: RequestId;
  action: PackageAction;
  archive_path?: string;
  item_id?: string;
}
export interface LibraryActionCommitRequest extends ConversationRequest {
  type: "library.action.commit";
  conversation_id: string;
  id?: RequestId;
  approval_id: string;
  confirmation_token: string;
  approved: boolean;
}
export interface LibraryReviewPlan {
  source: "local_zip" | "installed";
  destination: string;
  origin: string;
  files: string[];
  archive_files: string[];
  state_files: string[];
  permissions: Record<string, unknown>;
}
export function isLibraryReviewPlan(v: unknown): v is LibraryReviewPlan {
  if (!isPlainObject(v) || !["local_zip", "installed"].includes(v.source as string)
    || !isReviewText(v.destination, 4096) || !isReviewText(v.origin, 4096) || !isPlainObject(v.permissions)) return false;
  return [v.files, v.archive_files, v.state_files].every((items) => Array.isArray(items)
    && items.length <= 20000 && items.every((item) => isReviewText(item, 4096)))
    && JSON.stringify(v).length <= 256 * 1024;
}
export interface LibraryActionResult {
  action: PackageAction;
  review?: LibraryReviewPlan;
  status: "approval_required" | "installed" | "removed" | "cancelled" | "enabled" | "disabled";
  item_id: string; name: string; version: string; digest_sha256: string;
  size_bytes: number; file_count: number; tools: string[]; trust_level: string;
  approval_id: string | null; confirmation_token: string | null; expires_at: string | null;
}
export interface LibraryActionResultEvent extends ConversationEvent {
  type: "library.action.result";
  conversation_id: string;
  id?: RequestId;
  result: LibraryActionResult;
}
const LIBRARY_ACTION_STATUSES = ["approval_required", "installed", "removed", "cancelled", "enabled", "disabled"];
export function isLibraryActionResult(v: unknown): v is LibraryActionResult {
  if (!isPlainObject(v) || !PACKAGE_ACTIONS.includes(v.action as PackageAction) || !LIBRARY_ACTION_STATUSES.includes(v.status as string)) return false;
  return isReviewText(v.item_id, 64) && /^[a-z0-9][a-z0-9._-]{0,63}$/.test(v.item_id as string)
    && isReviewText(v.name, 160) && isReviewText(v.version, 160) && isReviewText(v.trust_level, 160)
    && typeof v.digest_sha256 === "string" && /^[a-f0-9]{64}$/.test(v.digest_sha256)
    && isCount(v.size_bytes, 4 * 1024 ** 3) && isCount(v.file_count, 20_000)
    && Array.isArray(v.tools) && v.tools.length <= 512 && v.tools.every((tool) => isReviewText(tool, 128))
    && (v.review === undefined || isLibraryReviewPlan(v.review))
    && [v.approval_id, v.confirmation_token, v.expires_at].every((item) => item === null || isReviewText(item, 200))
    && (v.status !== "approval_required" || (typeof v.approval_id === "string" && typeof v.confirmation_token === "string" && typeof v.expires_at === "string"));
}
export function pickLibraryActionResult(v: LibraryActionResult): LibraryActionResult {
  return { action: v.action, status: v.status, item_id: v.item_id, name: v.name, version: v.version, digest_sha256: v.digest_sha256,
    ...(v.review ? { review: structuredClone(v.review) } : {}),
    size_bytes: v.size_bytes, file_count: v.file_count, tools: [...v.tools], trust_level: v.trust_level,
    approval_id: v.approval_id, confirmation_token: v.confirmation_token, expires_at: v.expires_at };
}


export const MODEL_OPERATIONS = ["status", "connection", "download", "benchmark", "fallback"] as const;
export type ModelOperation = typeof MODEL_OPERATIONS[number];
export interface ModelActionRequest extends ConversationRequest {
  type: "model.action";
  conversation_id: string;
  id?: RequestId;
  operation: ModelOperation;
  alias?: string;
  model?: string;
  fallback_order?: string[];
  approval_id?: string;
  confirmation_token?: string;
}
export interface ModelActionResult {
  operation: ModelOperation;
  status: "ok" | "approval_required" | "unavailable";
  summary: string;
  details: Record<string, unknown>;
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
}
export interface ModelActionResultEvent extends ConversationEvent {
  type: "model.action.result";
  conversation_id: string;
  id?: RequestId;
  result: ModelActionResult;
}
export function isModelActionResult(v: unknown): v is ModelActionResult {
  if (!isPlainObject(v) || !MODEL_OPERATIONS.includes(v.operation as ModelOperation) || !["ok", "approval_required", "unavailable"].includes(String(v.status))
    || typeof v.summary !== "string" || v.summary.length > 1000 || !isPlainObject(v.details) || JSON.stringify(v.details).length > 128000) return false;
  if (![v.approval_id, v.confirmation_token, v.expires_at].every((s) => s === null || (typeof s === "string" && s.length <= 200))) return false;
  return v.status !== "approval_required" || (typeof v.approval_id === "string" && v.approval_id.length > 0 && v.confirmation_token === "models" && typeof v.expires_at === "string");
}


/**
 * Canal de actualizaciones (`release_channel`): comprobar y descargar un instalador de GitHub Releases con SHA-256.
 * Nunca ejecuta el instalador. `target`, `current_version` y `output_dir` los rellena solo el proceso principal
 * (plataforma, version de la app y dialogo nativo de carpeta): el renderer no envia rutas ni URL. El host retiene la
 * oferta verificada entre la comprobacion y la descarga.
 */
export const RELEASE_CHANNEL_OPERATIONS = ["check", "prepare_download", "download"] as const;
export type ReleaseChannelOperation = typeof RELEASE_CHANNEL_OPERATIONS[number];
export interface ReleaseChannelRequest extends ConversationRequest {
  type: "release.channel";
  conversation_id: string;
  id?: RequestId;
  operation: ReleaseChannelOperation;
  repository?: string;
  target?: string;
  current_version?: string;
  package_format?: "deb";
  output_dir?: string;
  approval_id?: string;
  confirmation_token?: string;
  approved?: boolean;
}
export const RELEASE_TARGETS = ["windows-x64", "windows-arm64", "macos-x64", "macos-arm64", "linux-x64", "linux-arm64"] as const;
export type ReleaseTarget = typeof RELEASE_TARGETS[number];
export interface ReleaseCandidate {
  repository: string;
  version: string;
  release_url: string;
  asset_name: string;
  size: number;
  sha256: string;
  target: ReleaseTarget;
}
export interface ReleaseDownload { path: string; sha256: string; size: number }
export const RELEASE_CHANNEL_STATUSES = ["current", "available", "approval_required", "downloaded", "cancelled", "failed"] as const;
export interface ReleaseChannelResult {
  operation: ReleaseChannelOperation;
  status: typeof RELEASE_CHANNEL_STATUSES[number];
  reason: string | null;
  candidate: ReleaseCandidate | null;
  destination: string | null;
  download: ReleaseDownload | null;
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
}
export interface ReleaseChannelResultEvent extends ConversationEvent {
  type: "release.channel.result";
  conversation_id: string;
  id?: RequestId;
  result: ReleaseChannelResult;
}
/** `owner/repo` de GitHub, con el mismo patron que valida el host. */
export const RELEASE_REPOSITORY_PATTERN = /^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}\/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}$/;
const RELEASE_MAX_BYTES = 1024 ** 3;
const hasHiddenCharacters = (v: string): boolean => /[\p{Cc}\p{Cf}]/u.test(v);
const isReleaseText = (v: unknown, cap: number): v is string => typeof v === "string" && v.length > 0 && v.length <= cap && !hasHiddenCharacters(v);
const isReleaseHash = (v: unknown): v is string => typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
function isReleaseCandidate(v: unknown): v is ReleaseCandidate {
  return isPlainObject(v) && typeof v.repository === "string" && RELEASE_REPOSITORY_PATTERN.test(v.repository)
    && typeof v.version === "string" && /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(v.version)
    && isReleaseText(v.release_url, 300) && !/\s/.test(v.release_url as string) && (v.release_url as string).startsWith(`https://github.com/${v.repository}/releases/tag/`)
    && typeof v.asset_name === "string" && /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,199}$/.test(v.asset_name)
    && isCount(v.size, RELEASE_MAX_BYTES) && (v.size as number) > 0 && isReleaseHash(v.sha256)
    && (RELEASE_TARGETS as readonly unknown[]).includes(v.target);
}
export function isReleaseChannelResult(v: unknown): v is ReleaseChannelResult {
  if (!isPlainObject(v) || !(RELEASE_CHANNEL_OPERATIONS as readonly unknown[]).includes(v.operation)
    || !(RELEASE_CHANNEL_STATUSES as readonly unknown[]).includes(v.status)
    || !(v.reason === null || (typeof v.reason === "string" && /^[a-z_]{1,48}$/.test(v.reason)))
    || !(v.candidate === null || isReleaseCandidate(v.candidate))
    || !(v.destination === null || isReleaseText(v.destination, 4096))
    || !(v.download === null || (isPlainObject(v.download) && isReleaseText(v.download.path, 4096) && isReleaseHash(v.download.sha256) && isCount(v.download.size, RELEASE_MAX_BYTES)))
    || ![v.approval_id, v.confirmation_token, v.expires_at].every((item) => item === null || isReleaseText(item, 200))) return false;
  const granted = v.approval_id !== null && v.confirmation_token !== null && v.expires_at !== null;
  if (v.status === "approval_required") return granted && v.candidate !== null && v.destination !== null && v.download === null && v.reason === null;
  if (v.approval_id !== null || v.confirmation_token !== null || v.expires_at !== null) return false;
  if (v.status === "current") return v.candidate === null && v.destination === null && v.download === null && v.reason === null;
  if (v.status === "available") return v.candidate !== null && v.destination === null && v.download === null && v.reason === null;
  if (v.status === "downloaded") return v.candidate !== null && v.download !== null && v.reason === null;
  if (v.status === "cancelled") return v.candidate !== null && v.download === null && v.reason === null;
  return v.reason !== null && v.download === null;
}
export function pickReleaseChannelResult(v: ReleaseChannelResult): ReleaseChannelResult {
  const c = v.candidate;
  return { operation: v.operation, status: v.status, reason: v.reason,
    candidate: c ? { repository: c.repository, version: c.version, release_url: c.release_url, asset_name: c.asset_name, size: c.size, sha256: c.sha256, target: c.target } : null,
    destination: v.destination, download: v.download ? { path: v.download.path, sha256: v.download.sha256, size: v.download.size } : null,
    approval_id: v.approval_id, confirmation_token: v.confirmation_token, expires_at: v.expires_at };
}


export type MemoryOperation = "status" | "dream" | "forget";
export interface MemoryActionRequest extends ConversationRequest {
  type: "memory.action";
  conversation_id: string;
  id?: RequestId;
  operation: MemoryOperation;
  pattern_id?: string;
  approval_id?: string;
  confirmation_token?: string;
}
export interface MemoryPattern { id: string; kind: "failure" | "repair"; module: string; summary: string }
export interface MemoryActionResult {
  operation: MemoryOperation;
  status: "ok" | "approval_required";
  summary: string;
  patterns: MemoryPattern[];
  approval_id: string | null;
  confirmation_token: string | null;
  expires_at: string | null;
}
export interface MemoryActionResultEvent extends ConversationEvent {
  type: "memory.action.result";
  conversation_id: string;
  id?: RequestId;
  result: MemoryActionResult;
}
export function isMemoryActionResult(v: unknown): v is MemoryActionResult {
  if (!isPlainObject(v) || !["status", "dream", "forget"].includes(String(v.operation)) || !["ok", "approval_required"].includes(String(v.status))
    || typeof v.summary !== "string" || v.summary.length > 1000 || !Array.isArray(v.patterns) || v.patterns.length > 100) return false;
  if (!v.patterns.every((p) => isPlainObject(p) && typeof p.id === "string" && /^[a-f0-9]{64}$/u.test(p.id) && ["failure", "repair"].includes(String(p.kind)) && typeof p.module === "string" && p.module.length <= 600 && typeof p.summary === "string" && p.summary.length <= 300)) return false;
  if (![v.approval_id, v.confirmation_token, v.expires_at].every((s) => s === null || (typeof s === "string" && s.length <= 200))) return false;
  return v.status !== "approval_required" || (typeof v.approval_id === "string" && v.approval_id.length > 0 && v.confirmation_token === v.operation && typeof v.expires_at === "string");
}

export interface MissionCancelRequest extends ConversationRequest {
  type: "mission.cancel";
  conversation_id: string;
  id?: RequestId;
  mission_id: string;
}
export interface MissionCancelResultEvent extends ConversationEvent {
  type: "mission.cancel.result";
  conversation_id: string;
  id?: RequestId;
  mission_id: string;
  job_id: string;
  status: string;
}

export interface RecoveryDecideRequest extends ConversationRequest {
  type: "recovery.decide";
  conversation_id: string;
  id?: RequestId;
  operation_id: string;
  decision: "resume" | "discard";
}

export interface MissionResumeRequest extends ConversationRequest {
  type: "mission.resume";
  conversation_id: string;
  id?: RequestId;
  mission_id: string;
}
export interface MissionResumeResultEvent extends ConversationEvent {
  type: "mission.resume.result";
  conversation_id: string;
  id?: RequestId;
  mission_id: string;
  job_id: string;
  status: string;
}
