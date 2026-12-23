import { create } from "zustand";
import { requestScopeChange } from "./scopeChange";
import type {
  AttachmentProgress,
  AttachmentExtractionResultEvent,
  AttachmentRef,
  BridgeEvent,
  ConversationId,
  ConversationSummary,
  CredentialDescriptor,
  ModelTarget,
  PermissionMode,
  PublicCommandDescriptor,
  ReasoningEffort,
  RuntimeStatus,
  TurnStatus,
  UiApprovalEvent,
  CloudEgressManifest,
  RequestId,
  MissionMode,
  TurnDetailsEvent,
} from "../shared/protocol";
import { CONTRACT_NAME, CORE_EVENT_TYPES, MAX_ATTACHMENT_IDS, PROTOCOL_VERSION, REQUEST_TYPES } from "../shared/protocol";
import { useUiStore } from "./uiStore";
import { getBridge, type AttachmentThumbnail, type SidecarState } from "./bridge";
import { useComposerBus } from "./components/composerBus";
import { i18n } from "./i18n";
import { reduceHistoryPage, type HistoryPageState } from "./historyModel";

export const normalizePath = (p: string): string => p.replace(/\\/g, "/");
export const isAuthorizedPath = (authorized: readonly string[], target: string): boolean => {
  const normTarget = normalizePath(target);
  return authorized.some((p) => normalizePath(p) === normTarget);
};
export interface UserMessage { kind: "user"; id: string; text: string; attachment_refs: AttachmentRef[]; createdAt: number; rejected?: boolean }
export interface PhaseInfo { stage: string; message: string; iteration: number }
/** Entrada del historial de fases de un turno: el evento `phase` tal cual + cuando llego (cliente). */
export type PhaseEntry = PhaseInfo & { at: number };
export interface AssistantMessage {
  kind: "assistant"; id: string; turnId: string; draftSeq: number; draftText: string;
  finalText: string | null; status: TurnStatus | null; streaming: boolean; abandoned: boolean;
  /** Fase actual (null al terminar el turno). */
  phase: PhaseInfo | null; createdAt: number;
  /** Historial de fases del turno, una entrada por evento `phase`. */
  phases: PhaseEntry[];
  historyTools?: readonly ToolResultEntry[];
  outcome?: import("../shared/protocol").TurnOutcomeEvent["outcome"];
  recoveryActions?: import("../shared/protocol").TurnOutcomeEvent["recovery_actions"];
  reviewPatchId?: string;
  /** Inicio del turno medido en el cliente (turn.start). */
  startedAt: number;
  /** Fin del turno medido en el cliente (turn.end); null mientras corre o en historial restaurado. */
  endedAt: number | null;
}
export interface ErrorMessage { kind: "error"; id: string; text: string; turnId?: string; createdAt: number }
export type ChatMessage = UserMessage | AssistantMessage | ErrorMessage;
export type ToastKind = "info" | "warn" | "error" | "success";
export interface Toast { id: string; kind: ToastKind; text: string }
export interface LogLine { id: string; level: string; message: string }
export interface ActivityItem { id: string; kind: string; payload: Record<string, unknown>; createdAt: number; requestId?: RequestId }
/**
 * Decision sobre una propuesta de patch. «pending» = aun sin decidir y con el gate abierto;
 * «unresolved» = el gate se cerro (fin de ejecucion o sidecar caido) sin decision confirmada.
 */
export type PatchDecision = "pending" | "approved" | "rejected" | "unresolved";
/**
 * Ultima propuesta de patch de la conversacion (evento `approval` kind=patch). Se conserva
 * al resolverse la aprobacion para que Cambios siga mostrando su diff. Que el usuario
 * apruebe NO significa que el runtime confirmara la aplicacion: no hay evento de ello.
 */
export interface PatchProposal {
  turnId: string; jobId?: string; summary: string; diff: string | null; files: string[];
  decision: PatchDecision; receivedAt: number;
}
/** Resultado de herramienta recibido (`tool.result`), con la correlacion que dio el bridge. */
export interface ToolResultEntry {
  id: string; name: string; result: Record<string, unknown>;
  requestId?: RequestId; turnId?: string; createdAt: number;
}
/** Herramientas que la propia UI lanza en segundo plano (menciones, editor): no son filas de la conversacion. */
export const UI_INTERNAL_TOOLS: readonly string[] = ["search_files", "search.cancel", "read_file"];
const MAX_TOOL_RESULTS = 100;
export interface PermissionWarningState { mode: PermissionMode; warning: string }
export interface ActiveFile {
  path: string; originalContent: string; content: string; saving: boolean; editable: boolean; extractor: string;
  /** Id propio del `write_file` en curso: correlaciona su tool.result, busy y error. */
  saveRequestId?: string;
  /** Contenido enviado en ese guardado: pasa a ser el original solo con tool.result ok. */
  savingContent?: string;
  /** El guardado espera aprobacion (tool.run con requires_approval). */
  saveApproval?: FileSaveApproval | null;
  saveError?: FileSaveError | null;
  /** El ultimo guardado termino bien (se borra al volver a editar). */
  saved?: boolean;
}
export interface FileSaveApproval { approvalId: string; turnId: string; token?: string }
export type FileSaveErrorKey = "busy" | "failed" | "cancelled" | "timeout";
export interface FileSaveError { key: FileSaveErrorKey; detail?: string }
/** Sin respuesta del runtime en este plazo, el guardado se da por fallido (nunca por hecho). */
export const FILE_SAVE_TIMEOUT_MS = 30_000;
export interface AttachmentProgressItemState {
  itemIndex: number; displayName?: string; bytesCopied: number; totalBytes: number | null;
  percentage: number | null; status: "copying" | "extracting" | "completed" | "rolling_back";
}
export interface AttachmentOperationState {
  itemIndex: number; itemCount: number; items: Record<number, AttachmentProgressItemState>;
  bytesCopied: number; totalBytes: number | null; percentage: number | null; currentPercentage: number | null;
  status: "copying" | "extracting" | "completed" | "rolling_back" | "failed" | "cancelled";
  finished: boolean; error?: string; errorCode?: string;
}

export type ModelCatalogStatus = "idle" | "loading" | "ready" | "error";

export interface ConversationState {
  summary: ConversationSummary;
  messages: ChatMessage[];
  historyHydrated: boolean;
  historyPage?: HistoryPageState;
  turnInFlight: boolean;
  sendPending: boolean;
  activeTurnId: string | null;
  pendingApproval: UiApprovalEvent | null;
  statusSnapshot: Record<string, unknown> | null;
  attachments: Record<string, AttachmentRef>;
  attachmentOrder: string[];
  attachmentOperations: Record<string, AttachmentOperationState>;
  attachmentExtractions?: Record<string, AttachmentExtractionResultEvent["extraction"]>;
  models: ModelTarget[];
  /** Consulta del catalogo de modelos de ESTA conversacion: sin catalogo recibido no se afirma que este vacio. */
  catalogStatus?: ModelCatalogStatus;
  catalogError?: string | null;
  /** Modelo solicitado con model.set y aun sin confirmar por model.changed (summary.model_target_id solo cambia al confirmar). */
  pendingModelId?: string | null;
  modelError?: string | null;
  pendingEffort?: ReasoningEffort | null;
  effortError?: string | null;
  commands: PublicCommandDescriptor[];
  model: ModelTarget | null;
  effort: ReasoningEffort | null;
  scope: Record<string, unknown> | null;
  permissionMode: PermissionMode;
  permissionWarning: PermissionWarningState | null;
  permissionDecisionMode: PermissionMode | null;
  searchSuggestions: string[];
  authorizedPaths: string[];
  activeFile: ActiveFile | null;
  /** Lectura pedida con openFile (id propio): solo su tool.result abre el visor (Memoria tiene el suyo). */
  fileOpen?: { path: string; requestId: string } | null;
  /** La ultima apertura fallo: el visor lo dice en vez de quedarse esperando. */
  fileOpenError?: { path: string; detail?: string } | null;
  activities: ActivityItem[];
  lastPatchProposal?: PatchProposal | null;
  toolResults?: ToolResultEntry[];
  latestTurnDetails?: TurnDetailsEvent;
  latestTurnRouting?: import("../shared/protocol").TurnRoutingEvent;
  selectedMissionMode?: MissionMode;
}

export interface NexoState {
  sidecarState: SidecarState; sidecarReason: string | null;
  protocolOk: boolean | null; protocolReported: string | null; capabilities: Record<string, unknown> | null;
  activeConversationId: ConversationId | null;
  conversationOrder: ConversationId[];
  conversationsById: Record<ConversationId, ConversationState>;
  conversationTombstones: Record<ConversationId, true>;
  models: ModelTarget[]; commands: PublicCommandDescriptor[]; parallelism: number;
  conversationSearch: string; catalogHydrated: boolean; credentials: CredentialDescriptor[];
  credentialError: string | null;
  workspace: string | null;
  conversationScope: Record<string, unknown> | null;
  permissionMode: PermissionMode; permissionWarning: PermissionWarningState | null; permissionDecisionMode: PermissionMode | null;
  searchSuggestions: string[]; activeFile: ActiveFile | null;
  messages: ChatMessage[]; turnInFlight: boolean; sendPending: boolean; activeTurnId: string | null;
  pendingApproval: UiApprovalEvent | null; statusSnapshot: Record<string, unknown> | null;
  toasts: Toast[]; logs: LogLine[]; activities: ActivityItem[];
  applyEvent: (event: BridgeEvent) => void;
  setSidecarState: (state: SidecarState, reason?: string | null) => void;
  hydrateCatalog: () => void;
  requestOlderHistory: () => void;
  activateConversation: (conversationId: ConversationId) => void;
  createConversation: () => void;
  renameConversation: (conversationId: ConversationId, title: string) => void;
  archiveConversation: (conversationId: ConversationId) => void;
  restoreConversation: (conversationId: ConversationId) => void;
  deleteConversation: (conversationId: ConversationId, confirmation: string) => boolean;
  setConversationSearch: (query: string) => void;
  openCredentials: () => void; refreshCredentials: () => void;
  clearCredentialError: () => void;
  saveCredential: (credentialName: string, secret: string) => boolean;
  deleteCredential: (credentialName: string) => boolean;
  setParallelism: (limit: number) => void;
  setModel: (conversationId: ConversationId, modelId: string) => void;
  requestModels: (conversationId: ConversationId) => void;
  setEffort: (conversationId: ConversationId, effort: ReasoningEffort) => void;
  sendChat: (text: string, attachmentIds?: string[]) => void;
  setMissionMode: (mode: MissionMode | undefined) => void;
  approve: (typedToken: string) => void; reject: () => void; cancelActive: () => void;
  approveFor: (conversationId: ConversationId, turnId: string, jobId: string, typedToken: string) => boolean;
  rejectFor: (conversationId: ConversationId, turnId: string, jobId: string) => boolean;
  requestStatus: () => void; requestConversation: () => void;
  setPermissionMode: (mode: PermissionMode) => void; confirmAutomatic: () => void;
  dismissPermissionWarning: () => void; resolvePermissionReduction: (apply: "interrupt_now" | "next_turn") => void;
  addWorkingDirectory: () => Promise<void>; openAsProject: () => Promise<void>;
  attachFiles: () => Promise<string[]>;
  stageDroppedFiles: (files: readonly File[]) => Promise<AttachmentRef[]>;
  stageClipboardImage: () => Promise<AttachmentRef[]>;
  removeAttachment: (attachmentId: string) => void;
  cancelAttachmentOperation: (operationId: string) => void;
  getAttachmentThumbnail: (attachmentId: string, maxEdge?: number) => Promise<AttachmentThumbnail | null>;
  openAttachment: (attachmentId: string) => void;
  revealAttachment: (attachmentId: string) => void;
  requestAttachmentExtraction: (attachmentId: string) => void;
  revealPath: (path: string) => Promise<void>;
  searchFileMentions: (query: string) => void; openFile: (path: string) => void;
  updateActiveFile: (content: string) => void; closeActiveFile: () => void; saveActiveFile: () => void;
  revertActiveFile: () => void; approveActiveFileSave: (typedToken: string) => void; cancelActiveFileSave: () => void;
  setWorkspace: (workspace: string | null) => void; pickWorkspace: () => Promise<void>;
  pushToast: (kind: ToastKind, text: string) => void; dismissToast: (id: string) => void;
}

export function selectBusy(state: NexoState): boolean {
  const active = activeConversation(state);
  return active !== null && (!active.historyHydrated || active.sendPending || active.summary.runtime_status === "queued" || active.summary.runtime_status === "running" || active.pendingApproval !== null);
}

const EMPTY_PROJECTION = {
  workspace: null, conversationScope: null, permissionMode: "ask" as PermissionMode,
  permissionWarning: null, permissionDecisionMode: null, searchSuggestions: [], activeFile: null,
  messages: [], turnInFlight: false, sendPending: false, activeTurnId: null,
  pendingApproval: null, statusSnapshot: null, activities: [],
  models: [] as ModelTarget[], commands: [] as PublicCommandDescriptor[],
};

export const useNexoStore = create<NexoState>()((set, get) => ({
  sidecarState: "starting", sidecarReason: null, protocolOk: null, protocolReported: null, capabilities: null,
  activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, parallelism: 1,
  catalogHydrated: false, credentials: [], credentialError: null,
  clearCredentialError: () => set({ credentialError: null }),
  conversationSearch: "", ...EMPTY_PROJECTION,
  toasts: [], logs: [],

  applyEvent: (event) => {
    set((state) => reduceEvent(state, event, get));
    if (event.type === "conversation.deleted") useComposerBus.getState().clearConversation(event.deleted_conversation_id);
  },
  setSidecarState: (sidecarState, reason) => set((state) => {
    if (sidecarState === "ready") return { sidecarState, sidecarReason: null };
    // Sin sidecar el catalogo deja de ser fiable: se vuelve a hidratar al reconectar.
    if (sidecarState === "starting") return { sidecarState, sidecarReason: null, catalogHydrated: false };
    state = { ...state, catalogHydrated: false };
    const conversationsById = Object.fromEntries(Object.entries(state.conversationsById).map(([id, conversation]) => [id, {
      ...conversation,
      turnInFlight: false,
      sendPending: false,
      activeTurnId: null,
      pendingApproval: null,
      lastPatchProposal: settleProposal(conversation.lastPatchProposal),
      // Sin sidecar no llegara confirmacion ni respuesta: se abandonan las solicitudes en vuelo.
      pendingModelId: null,
      pendingEffort: null,
      historyPage: conversation.historyPage ? { ...conversation.historyPage, requestId: null } : undefined,
      catalogStatus: conversation.catalogStatus === "loading" ? "idle" as const : conversation.catalogStatus,
      attachmentOperations: finishDisconnectedAttachmentOperations(conversation.attachmentOperations),
      messages: conversation.messages.map((message) => message.kind === "assistant" && message.streaming ? { ...message, streaming: false, status: "cancelled" as const, phase: null, endedAt: Date.now() } : message),
      summary: conversation.summary.runtime_status === "running" || conversation.summary.runtime_status === "queued" ? statusSummary(conversation.summary, "interrupted") : conversation.summary,
    }]));
    return project({ ...state, sidecarState, sidecarReason: reason ?? state.sidecarReason, conversationsById });
  }),
  hydrateCatalog: () => { getBridge()?.listConversations(true); },
  requestOlderHistory: () => {
    const state = get();
    const id = state.activeConversationId;
    const page = id ? state.conversationsById[id]?.historyPage : undefined;
    const bridge = getBridge();
    if (!id || !page?.nextBefore || page.requestId || !bridge?.requestHistory || (state.capabilities?.features as Record<string, unknown> | undefined)?.history_view !== 1) return;
    const requestId = `desktop-history-${globalThis.crypto.randomUUID()}`;
    set((current) => updateConversation(current, id, (conversation) => ({ ...conversation, historyPage: { ...page, requestId, error: null } })));
    bridge.requestHistory(id, page.nextBefore, 50, requestId);
    setTimeout(() => set((current) => updateConversation(current, id, (conversation) => conversation.historyPage?.requestId === requestId ? { ...conversation, historyPage: { ...conversation.historyPage, requestId: null, error: i18n.t("chat:historyTimeout") } } : conversation)), 20_000);
  },
  activateConversation: (conversationId) => {
    const conversation = get().conversationsById[conversationId];
    if (!conversation || conversation.summary.archived_at !== null) return;
    set((state) => project({ ...state, activeConversationId: conversationId }));
    const bridge = getBridge(); bridge?.activateConversation(conversationId); bridge?.requestConversation(conversationId); bridge?.requestStatus(conversationId); get().requestModels(conversationId); bridge?.listCommands(conversationId); bridge?.listCredentials(conversationId);
  },
  createConversation: () => getBridge()?.createConversation(),
  renameConversation: (conversationId, title) => { if (title.trim()) getBridge()?.renameConversation(conversationId, title.trim()); },
  archiveConversation: (conversationId) => getBridge()?.archiveConversation(conversationId),
  restoreConversation: (conversationId) => getBridge()?.restoreConversation(conversationId),
  deleteConversation: (conversationId, confirmation) => {
    // Tambien se borra la abierta y la que trabaja: el motor detiene su trabajo y mueve la activa antes de borrar.
    const conversation = get().conversationsById[conversationId];
    if (!conversation || !conversation.summary.updated_at || confirmation !== `borrar ${conversationId}`) return false;
    getBridge()?.deleteConversation(conversationId, confirmation, conversation.summary.updated_at); return true;
  },
  setConversationSearch: (conversationSearch) => set({ conversationSearch }),
  openCredentials: () => {
    // Las credenciales viven en la pantalla Modelos (ya no hay modal).
    set({ credentialError: null });
    const id = get().activeConversationId || get().conversationOrder[0] || "desktop-default";
    getBridge()?.listCredentials(id);
    useUiStore.getState().navigate("models");
  },
  refreshCredentials: () => {
    const id = get().activeConversationId || get().conversationOrder[0] || "desktop-default";
    getBridge()?.listCredentials(id);
  },
  saveCredential: (credentialName, secret) => {
    const id = get().activeConversationId || get().conversationOrder[0] || "desktop-default";
    const bridge = getBridge();
    if (!bridge || get().sidecarState !== "ready") return false;
    set({ credentialError: null });
    bridge.setCredential(id, credentialName, secret);
    return true;
  },
  deleteCredential: (credentialName) => {
    const id = get().activeConversationId || get().conversationOrder[0] || "desktop-default";
    const bridge = getBridge();
    if (!bridge || get().sidecarState !== "ready") return false;
    set({ credentialError: null });
    bridge.deleteCredential(id, credentialName);
    return true;
  },
  setParallelism: (limit) => { if (Number.isInteger(limit) && limit >= 1 && limit <= 8) getBridge()?.setParallelism(limit); },
  // La seleccion queda PENDIENTE hasta que el bridge confirme con model.changed / effort.changed;
  // summary.model_target_id y summary.reasoning_effort solo cambian con esa confirmacion.
  setModel: (conversationId, modelId) => {
    set((state) => updateConversation(state, conversationId, (c) => ({ ...c, pendingModelId: modelId, modelError: null })));
    getBridge()?.setModel(conversationId, modelId);
  },
  setEffort: (conversationId, effort) => {
    set((state) => updateConversation(state, conversationId, (c) => ({ ...c, pendingEffort: effort, effortError: null })));
    getBridge()?.setEffort(conversationId, effort);
  },
  requestModels: (conversationId) => {
    set((state) => updateConversation(state, conversationId, (c) => c.catalogStatus === "ready" ? c : { ...c, catalogStatus: "loading", catalogError: null }));
    getBridge()?.listModels?.(conversationId);
  },
  setMissionMode: (mode) => {
    const id = get().activeConversationId;
    if (id) set((state) => updateConversation(state, id, (conversation) => ({ ...conversation, selectedMissionMode: mode })));
  },
  sendChat: (text, attachmentIds = []) => {
    const conversationId = get().activeConversationId;
    if (!conversationId) return;
    const ids = validAttachmentIds(get().conversationsById[conversationId], attachmentIds);
    const trimmed = text.trim();
    if (!trimmed && ids.length === 0) return;
    set((state) => updateConversation(state, conversationId, (conversation) => ({
      ...conversation,
      sendPending: true,
      messages: [...conversation.messages, { kind: "user", id: uid(), text: trimmed, attachment_refs: ids.map((id) => conversation.attachments[id]).filter((ref): ref is AttachmentRef => ref !== undefined), createdAt: Date.now() }],
    })));
    const bridge = getBridge();
    if (!bridge || get().sidecarState !== "ready") {
      set((state) => updateConversation(state, conversationId, (conversation) => ({ ...conversation, sendPending: false })));
      get().pushToast("warn", i18n.t("system:notReadyToSend")); return;
    }
    const mode = get().conversationsById[conversationId]?.selectedMissionMode;
    if (mode && (get().capabilities?.features as Record<string, unknown> | undefined)?.mission_mode === 1) bridge.sendChat(conversationId, trimmed, ids, mode);
    else bridge.sendChat(conversationId, trimmed, ids);
  },
  approve: (typedToken) => {
    const conversationId = get().activeConversationId; if (!conversationId) return;
    const approval = get().conversationsById[conversationId]?.pendingApproval; if (!approval) return;
    get().approveFor(conversationId, approval.turn_id, approval.job_id ?? "", typedToken);
  },
  reject: () => {
    const conversationId = get().activeConversationId; if (!conversationId) return;
    const approval = get().conversationsById[conversationId]?.pendingApproval; if (!approval) return;
    get().rejectFor(conversationId, approval.turn_id, approval.job_id ?? "");
  },
  approveFor: (conversationId, turnId, jobId, typedToken) => {
    const target = get().conversationsById[conversationId];
    const approval = target?.pendingApproval;
    const bridge = getBridge(); if (!bridge || get().sidecarState !== "ready") return false;
    if (!approval || target?.sendPending || approval.turn_id !== turnId || (approval.job_id ?? "") !== jobId) return false;
    bridge.approve(conversationId, turnId, jobId, typedToken || undefined);
    set((state) => updateConversation(state, conversationId, (conversation) => ({ ...conversation, sendPending: true, lastPatchProposal: withDecision(conversation.lastPatchProposal, turnId, jobId, "approved") })));
    return true;
  },
  rejectFor: (conversationId, turnId, jobId) => {
    const target = get().conversationsById[conversationId];
    const approval = target?.pendingApproval;
    const bridge = getBridge(); if (!bridge || get().sidecarState !== "ready") return false;
    if (!approval || target?.sendPending || approval.turn_id !== turnId || (approval.job_id ?? "") !== jobId) return false;
    bridge.reject(conversationId, turnId, jobId);
    set((state) => updateConversation(state, conversationId, (conversation) => ({ ...conversation, sendPending: true, lastPatchProposal: withDecision(conversation.lastPatchProposal, turnId, jobId, "rejected") })));
    return true;
  },
  cancelActive: () => {
    const conversationId = get().activeConversationId; if (!conversationId) return;
    const turnId = get().conversationsById[conversationId]?.activeTurnId; if (!turnId) return;
    getBridge()?.cancel(conversationId, turnId);
    set((state) => updateConversation(state, conversationId, (conversation) => ({ ...conversation, messages: updateTurn(conversation.messages, turnId, (message) => ({ ...message, abandoned: true })) })));
  },
  requestStatus: () => { const id = get().activeConversationId; if (id) getBridge()?.requestStatus(id); },
  requestConversation: () => { const id = get().activeConversationId; if (id) getBridge()?.requestConversation(id); },
  setPermissionMode: (mode) => {
    const id = get().activeConversationId;
    if (id) {
      set((state) => updateConversation(state, id, (c) => ({ ...c, permissionWarning: null })));
      getBridge()?.setPermission(id, mode);
    }
  },
  confirmAutomatic: () => {
    const id = get().activeConversationId;
    if (id) {
      set((state) => updateConversation(state, id, (c) => ({ ...c, permissionWarning: null })));
      getBridge()?.setPermission(id, "automatic", true);
    }
  },
  dismissPermissionWarning: () => { const id = get().activeConversationId; if (id) set((state) => updateConversation(state, id, (c) => ({ ...c, permissionWarning: null }))); },
  resolvePermissionReduction: (apply) => {
    const id = get().activeConversationId;
    const c = id ? get().conversationsById[id] : undefined;
    if (id && c?.permissionDecisionMode) {
      set((state) => updateConversation(state, id, (conv) => ({ ...conv, permissionDecisionMode: null })));
      getBridge()?.setPermission(id, c.permissionDecisionMode, false, apply);
    }
  },
  addWorkingDirectory: async () => { const id = get().activeConversationId; const bridge = getBridge(); if (!id || !bridge) return; const selected = await bridge.pickDirectory(); if (selected) requestScopeChange(id, selected, "add_working_directory"); },
  openAsProject: async () => { const id = get().activeConversationId; const bridge = getBridge(); if (!id || !bridge) return; const selected = await bridge.pickDirectory(); if (selected) requestScopeChange(id, selected, "open_as_project"); },
  attachFiles: async () => {
    const id = get().activeConversationId; const bridge = getBridge(); if (!id || !bridge) return [];
    try { const refs = (await bridge.stagePickedFiles(id)).filter((ref) => ref.conversation_id === id); storeAttachments(set, id, refs); return get().activeConversationId === id && !get().conversationTombstones[id] ? refs.map((ref) => ref.attachment_id) : []; } catch { return []; }
  },
  stageDroppedFiles: async (files) => { const id = get().activeConversationId; const bridge = getBridge(); if (!id || !bridge) return []; try { const refs = (await bridge.stageDroppedFiles(id, files)).filter((ref) => ref.conversation_id === id); storeAttachments(set, id, refs); return get().activeConversationId === id && !get().conversationTombstones[id] ? refs : []; } catch { return []; } },
  stageClipboardImage: async () => { const id = get().activeConversationId; const bridge = getBridge(); if (!id || !bridge) return []; try { const refs = (await bridge.stageClipboardImage(id)).filter((ref) => ref.conversation_id === id); storeAttachments(set, id, refs); return get().activeConversationId === id && !get().conversationTombstones[id] ? refs : []; } catch { return []; } },
  removeAttachment: (attachmentId) => { const id = get().activeConversationId; if (!id || !get().conversationsById[id]?.attachments[attachmentId]) return; getBridge()?.removeAttachment(id, attachmentId); },
  cancelAttachmentOperation: (operationId) => {
    const id = get().activeConversationId; const bridge = getBridge(); const operation = id ? get().conversationsById[id]?.attachmentOperations[operationId] : undefined;
    if (!id || !bridge || !operation || operation.finished) return;
    set((state) => updateConversation(state, id, (conversation) => ({ ...conversation, attachmentOperations: { ...conversation.attachmentOperations, [operationId]: { ...operation, status: "rolling_back", error: "Cancelacion solicitada." } } })));
    bridge.cancelAttachment(id, operationId);
  },
  getAttachmentThumbnail: async (attachmentId, maxEdge = 512) => {
    const id = get().activeConversationId; const conversation = id ? get().conversationsById[id] : undefined;
    if (!id || !conversation?.attachments[attachmentId]) return null;
    return await getBridge()?.getAttachmentThumbnail(id, attachmentId, maxEdge) ?? null;
  },
  openAttachment: (attachmentId) => {
    const id = get().activeConversationId; if (id && get().conversationsById[id]?.attachments[attachmentId]) getBridge()?.openAttachment(id, attachmentId);
  },
  revealAttachment: (attachmentId) => {
    const id = get().activeConversationId; if (id && get().conversationsById[id]?.attachments[attachmentId]) getBridge()?.revealAttachment(id, attachmentId);
  },
  requestAttachmentExtraction: (attachmentId) => {
    const id = get().activeConversationId;
    const conversation = id ? get().conversationsById[id] : undefined;
    if (!id || !conversation || !Object.hasOwn(conversation.attachments, attachmentId)
      || conversation.attachments[attachmentId].conversation_id !== id) return;
    getBridge()?.requestAttachmentExtraction(id, attachmentId);
  },
  revealPath: async () => { get().pushToast("warn", i18n.t("system:revealPathDisabled")); },
  searchFileMentions: (query) => { const id = get().activeConversationId; if (!id) return; if (!query.trim()) { set((state) => updateConversation(state, id, (c) => ({ ...c, searchSuggestions: [] }))); return; } getBridge()?.runTool(id, "search_files", { query: query.trim(), mode: "name_path", max_results: 10, time_budget: 0.4 }); },
  openFile: (filePath) => {
    const id = get().activeConversationId;
    const conversation = id ? get().conversationsById[id] : undefined;
    if (!id || !conversation || !isAuthorizedPath(conversation.authorizedPaths, filePath)) {
      get().pushToast("warn", i18n.t("system:fileNotAuthorized"));
      return;
    }
    // El visor vive en la pestana Archivos del panel derecho: se muestra ya, con «Abriendo…».
    useUiStore.getState().setPanelTab("files");
    const current = conversation.activeFile;
    // Un borrador sin guardar nunca se pisa al abrir otro archivo.
    if (current && normalizePath(current.path) !== normalizePath(filePath) && (current.content !== current.originalContent || current.saving || current.saveApproval)) {
      get().pushToast("warn", i18n.t("system:fileUnsavedBlocksOpen", { name: baseName(current.path) }));
      return;
    }
    const requestId = `desktop-file-read-${uid()}`;
    set((state) => updateConversation(state, id, (c) => ({ ...c, fileOpen: { path: filePath, requestId }, fileOpenError: null })));
    getBridge()?.runTool(id, "read_file", { path: filePath, max_chars: 200_000 }, undefined, undefined, undefined, requestId);
  },
  updateActiveFile: (content) => { const id = get().activeConversationId; if (id) set((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile?.editable && !c.activeFile.saving && !c.activeFile.saveApproval ? { ...c.activeFile, content, saved: false, saveError: null } : c.activeFile }))); },
  closeActiveFile: () => {
    const id = get().activeConversationId;
    const file = id ? get().conversationsById[id]?.activeFile : undefined;
    if (!id || !file) return;
    if (file.saveApproval) { try { getBridge()?.cancel(id, file.saveApproval.turnId); } catch { /* el runtime caduca la aprobacion */ } }
    set((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: null })));
  },
  revertActiveFile: () => { const id = get().activeConversationId; if (id) set((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile && !c.activeFile.saving && !c.activeFile.saveApproval ? { ...c.activeFile, content: c.activeFile.originalContent, saveError: null } : c.activeFile }))); },
  saveActiveFile: () => {
    const id = get().activeConversationId;
    const c = id ? get().conversationsById[id] : undefined;
    const file = c?.activeFile;
    if (!id || !file || !file.editable || file.saving || file.saveApproval || file.content === file.originalContent || !isAuthorizedPath(c.authorizedPaths, file.path)) return;
    startFileSave(id, file.path, file.content);
  },
  approveActiveFileSave: (typedToken) => {
    const id = get().activeConversationId;
    const file = id ? get().conversationsById[id]?.activeFile : undefined;
    const approval = file?.saveApproval;
    if (!id || !file || !approval || file.savingContent === undefined) return;
    if (approval.token !== undefined && typedToken.trim() !== approval.token.trim()) return;
    startFileSave(id, file.path, file.savingContent, approval, typedToken.trim() || undefined);
  },
  cancelActiveFileSave: () => {
    const id = get().activeConversationId;
    const file = id ? get().conversationsById[id]?.activeFile : undefined;
    if (!id || !file?.saveApproval) return;
    try { getBridge()?.cancel(id, file.saveApproval.turnId); } catch { /* el runtime caduca la aprobacion */ }
    set((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile ? { ...c.activeFile, saveApproval: null, saveRequestId: undefined, savingContent: undefined, saving: false, saveError: { key: "cancelled" } } : null })));
  },
  setWorkspace: (workspace) => set({ workspace }),
  pickWorkspace: async () => { const selected = await getBridge()?.pickWorkspace(); if (selected) set({ workspace: selected }); },
  pushToast: (kind, text) => set((state) => ({ toasts: [...state.toasts, { id: uid(), kind, text }].slice(-5) })),
  dismissToast: (id) => set((state) => ({ toasts: state.toasts.filter((toast) => toast.id !== id) })),
}));

/** Un handshake sin mission_mode invalida la seleccion previa: no debe reaparecer al renegociar. */
function clearMissionModes(byId: Record<string, ConversationState>): Record<string, ConversationState> {
  const next: Record<string, ConversationState> = {};
  for (const [id, conversation] of Object.entries(byId)) next[id] = conversation.selectedMissionMode === undefined ? conversation : { ...conversation, selectedMissionMode: undefined };
  return next;
}

function reduceEvent(state: NexoState, event: BridgeEvent, get: () => NexoState): NexoState {
  if (event.type === "ready") return { ...state, conversationsById: (event.capabilities.features as Record<string, unknown> | undefined)?.mission_mode === 1 ? state.conversationsById : clearMissionModes(state.conversationsById), protocolOk: event.contract === CONTRACT_NAME && event.protocol === PROTOCOL_VERSION && hasEssentialCapabilities(event.capabilities), protocolReported: event.protocol, capabilities: event.capabilities };
  if (event.type === "conversation.catalog") {
    const catalogIds = new Set(event.conversations.map((item) => item.conversation_id));
    const conversationsById: Record<ConversationId, ConversationState> = {};
    const conversationTombstones = { ...state.conversationTombstones };
    for (const id of state.conversationOrder) if (!catalogIds.has(id)) conversationTombstones[id] = true;
    for (const summary of event.conversations) {
      conversationsById[summary.conversation_id] = mergeSummary(state.conversationsById[summary.conversation_id], summary);
      delete conversationTombstones[summary.conversation_id];
    }
    const activeConversationId = event.active_conversation_id && conversationsById[event.active_conversation_id] ? event.active_conversation_id : null;
    return project({ ...state, catalogHydrated: true, conversationsById, conversationTombstones, conversationOrder: event.conversations.map((item) => item.conversation_id), activeConversationId });
  }
  if (event.type === "conversation.changed") {
    const id = event.conversation.conversation_id;
    const conversationTombstones = { ...state.conversationTombstones }; delete conversationTombstones[id];
    const next = { ...state, conversationTombstones, conversationsById: { ...state.conversationsById, [id]: mergeSummary(state.conversationsById[id], event.conversation) }, conversationOrder: state.conversationOrder.includes(id) ? state.conversationOrder : [...state.conversationOrder, id], ...(event.change === "active" ? { activeConversationId: id } : {}) }; return project(next);
  }
  if (event.type === "conversation.deleted") { const id = event.deleted_conversation_id; const conversationsById = { ...state.conversationsById }; delete conversationsById[id]; return project({ ...state, conversationsById, conversationTombstones: { ...state.conversationTombstones, [id]: true }, conversationOrder: state.conversationOrder.filter((item) => item !== id), activeConversationId: state.activeConversationId === id ? null : state.activeConversationId }); }
  if (event.type === "parallelism.changed") return { ...state, parallelism: clampParallelism(event.parallelism) };
  if (event.type === "credentials.catalog") return { ...state, credentials: event.credentials, credentialError: null };
  if (event.type === "credential.changed") {
    const text = i18n.t(event.action === "saved" ? "system:credentialSaved" : "system:credentialDeleted", { name: event.credential_name });
    const toast: Toast = { id: uid(), kind: "success", text };
    return { ...state, credentialError: null, toasts: [...state.toasts, toast].slice(-5) };
  }
  if (event.type === "log") return { ...state, logs: [...state.logs.slice(-199), { id: uid(), level: event.level, message: event.message }] };
  if (event.type === "error" && event.code === "delete_work_pending") {
    // El motor pidio detener la conversacion pero no paro a tiempo y no borro nada. Va como aviso (con acentos: el texto del motor es ASCII), no como fila del chat.
    const toast: Toast = { id: uid(), kind: "error", text: i18n.t("shell:sidebar.deleteWorkPending") };
    return { ...state, toasts: [...state.toasts, toast].slice(-5) };
  }
  if (event.type === "error" && typeof event.id === "string" && event.id.startsWith("desktop-credential-")) {
    const toast: Toast = { id: uid(), kind: "error", text: event.message };
    return { ...state, credentialError: event.message, toasts: [...state.toasts, toast].slice(-5) };
  }
  if (event.type === "error" && !event.conversation_id) {
    const toast: Toast = { id: uid(), kind: "error", text: event.message };
    return { ...state, toasts: [...state.toasts, toast].slice(-5) };
  }
  const conversationId = "conversation_id" in event ? event.conversation_id : undefined;
  if (!conversationId) return state;
  if (state.conversationTombstones[conversationId] || !state.conversationsById[conversationId]) return state;
  return updateConversation(state, conversationId, (conversation) => reduceConversation(conversation, event, get));
}

function reduceConversation(conversation: ConversationState, event: BridgeEvent, get: () => NexoState): ConversationState {
  const fileSignal = event.type === "busy" || event.type === "error" ? reduceFileSignal(conversation, event) : null;
  if (fileSignal) return fileSignal;
  switch (event.type) {
    case "turn.routing": {
      const lastTurn = [...conversation.messages].reverse().find((message) => message.kind === "assistant");
      return lastTurn?.kind === "assistant" && lastTurn.turnId === event.turn_id ? { ...conversation, latestTurnRouting: event } : conversation;
    }
    case "turn.details": {
      const lastTurn = [...conversation.messages].reverse().find((message) => message.kind === "assistant");
      const messages = updateTurn(conversation.messages, event.turn_id, (message) => ({
        ...message, reviewPatchId: event.details.patch_id ?? undefined,
      }));
      return {
        ...conversation, messages,
        ...(lastTurn?.kind === "assistant" && lastTurn.turnId === event.turn_id ? { latestTurnDetails: event } : {}),
      };
    }
    case "ack": return conversation;
    case "busy": {
      if (typeof event.id === "string" && (event.id.startsWith("desktop-graph-") || (event.id.startsWith("desktop-response-mode-") || event.id.startsWith("desktop-cloud-policy-") || event.id.startsWith("desktop-isolation-") || event.id.startsWith("desktop-extraction-update-") || event.id.startsWith("desktop-review-") || event.id.startsWith("desktop-mission-") || event.id.startsWith("desktop-view-")))) return { ...conversation, activities: [...conversation.activities.slice(-199), { id: uid(), kind: "request.busy", payload: {}, requestId: event.id, createdAt: Date.now() }] };
      return releaseSettingRequestsOnBusy({ ...conversation, sendPending: false });
    }
    case "turn.start": {
      // Un turn.start repetido (replay) conserva el mensaje existente con sus fases e inicio.
      if (conversation.messages.some((m) => m.kind === "assistant" && m.turnId === event.turn_id)) return { ...conversation, sendPending: false, turnInFlight: true, activeTurnId: event.turn_id, summary: statusSummary(conversation.summary, "running") };
      const now = Date.now();
      const message: AssistantMessage = { kind: "assistant", id: uid(), turnId: event.turn_id, draftSeq: 0, draftText: "", finalText: null, status: null, streaming: true, abandoned: false, phase: null, createdAt: now, phases: [], startedAt: now, endedAt: null };
      return { ...conversation, latestTurnDetails: undefined, latestTurnRouting: undefined, messages: [...conversation.messages, message], sendPending: false, turnInFlight: true, activeTurnId: event.turn_id, summary: statusSummary(conversation.summary, "running") };
    }
    case "phase": return { ...conversation, messages: updateStreamingTurn(conversation.messages, event.turn_id, (m) => ({ ...m, phase: { stage: event.stage, message: event.message, iteration: event.iteration }, phases: [...m.phases, { stage: event.stage, message: event.message, iteration: event.iteration, at: Date.now() }].slice(-MAX_PHASES) })) };
    case "draft.reset": return { ...conversation, messages: updateStreamingTurn(conversation.messages, event.turn_id, (m) => m.finalText === null ? { ...m, draftSeq: event.draft_seq, draftText: "" } : m) };
    case "token": return { ...conversation, messages: updateStreamingTurn(conversation.messages, event.turn_id, (m) => m.finalText !== null || event.draft_seq < m.draftSeq ? m : event.draft_seq > m.draftSeq ? { ...m, draftSeq: event.draft_seq, draftText: event.text } : { ...m, draftText: m.draftText + event.text }) };
    case "approval": { const pendingApproval = approvalForUi(event); const lastPatchProposal: PatchProposal | null = pendingApproval.kind === "patch" ? { turnId: pendingApproval.turn_id, ...(pendingApproval.job_id !== undefined ? { jobId: pendingApproval.job_id } : {}), summary: pendingApproval.summary, diff: typeof pendingApproval.diff === "string" ? pendingApproval.diff : null, files: [...(pendingApproval.files ?? [])], decision: "pending", receivedAt: Date.now() } : conversation.lastPatchProposal ?? null; return { ...conversation, pendingApproval, lastPatchProposal, summary: statusSummary(conversation.summary, "awaiting_approval") }; }
    case "message": return { ...conversation, messages: updateStreamingTurn(conversation.messages, event.turn_id, (m) => m.abandoned ? m : { ...m, finalText: event.text }) };
    case "turn.outcome": return { ...conversation, messages: updateTurn(conversation.messages, event.turn_id, (m) => ({
      ...m, outcome: event.outcome, recoveryActions: event.recovery_actions,
    })) };
    case "turn.end": {
      const endedActiveTurn = conversation.activeTurnId === event.turn_id;
      const resolvedApproval = conversation.pendingApproval?.turn_id === event.turn_id;
      // Un fallo terminal de la decision conserva el gate para que el usuario
      // pueda reintentar; un exito si lo consume definitivamente.
      const approvalSucceeded = resolvedApproval && event.status === "ok";
      const approvalRetryable = resolvedApproval && (event.status === "error" || event.status === "cancelled");
      return {
        ...conversation,
        turnInFlight: endedActiveTurn ? false : conversation.turnInFlight,
        sendPending: endedActiveTurn || approvalRetryable || approvalSucceeded ? false : conversation.sendPending,
        activeTurnId: endedActiveTurn ? null : conversation.activeTurnId,
        pendingApproval: approvalSucceeded ? null : conversation.pendingApproval,
        // Si la decision falla o se cancela, el gate sigue abierto (approvalRetryable): la
        // propuesta vuelve a «pendiente» en vez de seguir afirmando una decision no aplicada.
        lastPatchProposal: approvalRetryable && conversation.lastPatchProposal?.turnId === event.turn_id && conversation.lastPatchProposal.decision !== "pending" ? { ...conversation.lastPatchProposal, decision: "pending" as const } : conversation.lastPatchProposal,
        messages: updateTurn(conversation.messages, event.turn_id, (m) => ({ ...m, streaming: false, status: event.status, phase: null, endedAt: Date.now() })),
        summary: statusSummary(conversation.summary, runtimeFromTurn(event.status)),
      };
    }
    case "error": {
      if (event.id && event.id === conversation.historyPage?.requestId) return { ...conversation, historyPage: { ...conversation.historyPage, requestId: null, error: event.message } };
      if (typeof event.id === "string" && (event.id.startsWith("desktop-graph-") || (event.id.startsWith("desktop-response-mode-") || event.id.startsWith("desktop-cloud-policy-") || event.id.startsWith("desktop-isolation-") || event.id.startsWith("desktop-extraction-update-") || event.id.startsWith("desktop-review-") || event.id.startsWith("desktop-mission-") || event.id.startsWith("desktop-view-")))) return { ...conversation, activities: [...conversation.activities.slice(-199), { id: uid(), kind: "request.error", payload: { message: event.message }, requestId: event.id, createdAt: Date.now() }] };
      const rejected = rejectedSettingRequest(conversation, event);
      if (rejected) return { ...rejected, messages: [...rejected.messages, { kind: "error", id: uid(), text: event.message, turnId: event.turn_id, createdAt: Date.now() }] };
      const operationId = attachmentOperationId(conversation, event);
      if (operationId) return reduceAttachmentError(conversation, operationId, event);
      const errorMatchesPendingApproval = conversation.pendingApproval?.turn_id === event.turn_id;
      const errorMatchesActiveTurn = conversation.activeTurnId === event.turn_id;
      // Un error de otro turno no puede desbloquear una decision ya enviada.
      const clearsPendingSend = conversation.pendingApproval === null || errorMatchesPendingApproval || errorMatchesActiveTurn;
      return { ...conversation, sendPending: clearsPendingSend ? false : conversation.sendPending, messages: [...conversation.messages, { kind: "error", id: uid(), text: event.message, turnId: event.turn_id, createdAt: Date.now() }] };
    }
    case "status": return { ...conversation, statusSnapshot: event.snapshot };
    case "runtime.status": { if (event.operation_id && isAttachmentOperationId(conversation, event.operation_id)) return conversation; const terminal = event.status === "idle" || event.status === "failed" || event.status === "interrupted"; return { ...conversation, summary: { ...conversation.summary, runtime_status: event.status, queued_position: event.status === "queued" ? conversation.summary.queued_position : null }, ...(terminal ? { turnInFlight: false, sendPending: false, activeTurnId: null, pendingApproval: null, lastPatchProposal: settleProposal(conversation.lastPatchProposal) } : {}) }; }
    case "queued_position": return { ...conversation, summary: { ...conversation.summary, queued_position: event.position, runtime_status: "queued" } };
    case "conversation.scope": { const mode = event.scope.permission_mode; return { ...conversation, scope: event.scope, permissionMode: mode === "accept_edits" || mode === "automatic" ? mode : "ask", permissionWarning: null }; }
    case "conversation.history": {
      if (conversation.historyPage) return conversation;
      const refs = event.messages.flatMap((message) => message.attachment_refs ?? []);
      const withRefs = putAttachments(conversation, refs);
      const history = restoreHistory(event.messages);
      const preserveLiveTail = conversation.turnInFlight || conversation.sendPending;
      const liveTail = preserveLiveTail
        ? conversation.messages.filter((message) => !isRestoredHistory(message))
        : [];
      return { ...withRefs, historyHydrated: true, messages: preserveLiveTail ? [...history, ...liveTail] : history };
    }
    case "conversation.history.page": return reduceHistoryPage(conversation, event);
    case "attachment.progress": return reduceAttachmentProgress(conversation, event.operation_id, event.progress);
    case "attachment.staged": return completeAttachmentStage(conversation, event.operation_id, event.attachments);
    case "attachment.removed": {
      const attachments = { ...conversation.attachments };
      const attachmentExtractions = { ...conversation.attachmentExtractions };
      delete attachments[event.attachment_id];
      delete attachmentExtractions[event.attachment_id];
      return { ...conversation, attachments, attachmentExtractions, attachmentOrder: conversation.attachmentOrder.filter((id) => id !== event.attachment_id) };
    }
    case "attachment.extraction.result": {
      if (!Object.hasOwn(conversation.attachments, event.attachment_id)
        || conversation.attachments[event.attachment_id].conversation_id !== event.conversation_id) return conversation;
      return { ...conversation, attachmentExtractions: { ...conversation.attachmentExtractions, [event.attachment_id]: event.extraction } };
    }
    case "model.catalog": return { ...conversation, models: event.models, catalogStatus: "ready", catalogError: null };
    case "model.changed": return { ...conversation, model: event.model, pendingModelId: null, modelError: null, summary: { ...conversation.summary, model_target_id: event.model.target_id } };
    case "effort.changed": return { ...conversation, effort: event.effort, pendingEffort: null, effortError: null, summary: { ...conversation.summary, reasoning_effort: event.effort } };
    case "commands.catalog": return { ...conversation, commands: event.commands };
    case "credentials.catalog":
    case "credential.changed": return conversation;
    case "permission.warning": return { ...conversation, permissionWarning: { mode: event.mode, warning: event.warning } };
    case "permission.change": return event.status === "requires_decision" ? { ...conversation, permissionDecisionMode: event.mode } : event.status === "applied" ? { ...conversation, permissionMode: event.mode, permissionDecisionMode: null, permissionWarning: null } : event.status === "pending_next_turn" ? { ...conversation, permissionDecisionMode: null, permissionWarning: null } : conversation;
    case "activity": return { ...conversation, activities: [...conversation.activities.slice(-199), { id: uid(), kind: event.kind, payload: event.payload, createdAt: Date.now() }] };
    case "tool.result": return reduceToolResult(conversation, event, get);
    default: return conversation;
  }
}

function reduceToolResult(conversation: ConversationState, event: Extract<BridgeEvent, { type: "tool.result" }>, get: () => NexoState): ConversationState {
  const status = typeof event.result.status === "string" ? event.result.status : "unknown";
  let next = { ...conversation, activities: [...conversation.activities.slice(-199), { id: uid(), kind: `tool.result:${event.name}`, payload: event.result, createdAt: Date.now(), ...(event.id !== undefined ? { requestId: event.id } : {}) }] };
  if (!UI_INTERNAL_TOOLS.includes(event.name) || (event.id === undefined && event.turn_id && conversation.messages.some((message) => message.kind === "assistant" && message.turnId === event.turn_id))) {
    const entry: ToolResultEntry = { id: uid(), name: event.name, result: event.result, ...(event.id !== undefined ? { requestId: event.id } : {}), ...(event.turn_id ? { turnId: event.turn_id } : {}), createdAt: Date.now() };
    next = { ...next, toolResults: [...(conversation.toolResults ?? []).slice(-(MAX_TOOL_RESULTS - 1)), entry] };
  }
  const artifacts = event.result.artifacts && typeof event.result.artifacts === "object" && !Array.isArray(event.result.artifacts) ? event.result.artifacts as Record<string, unknown> : {};
  if (event.name === "search_files") {
    const results = Array.isArray(artifacts.results) ? artifacts.results : [];
    const paths = results.map((item) => item && typeof item === "object" ? (item as Record<string, unknown>).path : undefined).filter((item): item is string => typeof item === "string").slice(0, 10);
    const normalizedPaths = paths.map(normalizePath);
    next = { ...next, searchSuggestions: paths, authorizedPaths: [...new Set([...next.authorizedPaths, ...paths, ...normalizedPaths])] };
  }
  if (event.name === "write_file" && next.activeFile?.saveRequestId !== undefined && event.id === next.activeFile.saveRequestId) {
    next = { ...next, activeFile: reduceFileSaveResult(next.activeFile, event) };
  }
  // Solo la lectura pedida con openFile (mismo id) abre el visor: un read_file ajeno de la
  // misma ruta (p. ej. NEXO.md desde Memoria, o el modelo) no lo abre ni lo sustituye.
  const pendingOpen = next.fileOpen;
  if (event.name === "read_file" && pendingOpen && event.id !== undefined && event.id === pendingOpen.requestId) {
    const filePath = typeof artifacts.path === "string" ? artifacts.path : "";
    if (status === "ok" && typeof event.result.output === "string" && filePath && isAuthorizedPath(next.authorizedPaths, filePath)) {
      next = { ...next, fileOpen: null, fileOpenError: null, activeFile: { path: filePath, originalContent: event.result.output, content: event.result.output, saving: false, editable: artifacts.extractor === "text", extractor: String(artifacts.extractor ?? "unknown") } };
    } else {
      next = { ...next, fileOpen: null, fileOpenError: { path: pendingOpen.path, ...(typeof event.result.blocked_reason === "string" ? { detail: event.result.blocked_reason } : {}) } };
    }
  }
  void get;
  return next;
}

/** El gate de aprobacion se cerro: una propuesta aun «pendiente» ya no se puede decidir. */
function settleProposal(proposal: PatchProposal | null | undefined): PatchProposal | null {
  if (!proposal) return null;
  return proposal.decision === "pending" ? { ...proposal, decision: "unresolved" } : proposal;
}

function withDecision(proposal: PatchProposal | null | undefined, turnId: string, jobId: string, decision: PatchDecision): PatchProposal | null {
  if (!proposal) return null;
  if (proposal.turnId !== turnId || (proposal.jobId ?? "") !== jobId) return proposal;
  return { ...proposal, decision };
}

function approvalForUi(event: Extract<BridgeEvent, { type: "approval" }>): UiApprovalEvent {
  if (event.kind !== "cloud_fallback" && event.kind !== "provider_egress") return {
    type: "approval",
    conversation_id: event.conversation_id,
    turn_id: event.turn_id,
    kind: event.kind,
    confirm_strict: event.confirm_strict,
    summary: event.summary,
    ...(event.confirmation_token !== undefined ? { confirmation_token: event.confirmation_token } : {}),
    ...(event.job_id !== undefined ? { job_id: event.job_id } : {}),
    ...(event.files !== undefined ? { files: [...event.files] } : {}),
    ...(event.diff !== undefined ? { diff: event.diff } : {}),
  };
  return {
    type: "approval",
    conversation_id: event.conversation_id,
    turn_id: event.turn_id,
    kind: event.kind,
    confirm_strict: event.confirm_strict,
    summary: event.summary,
    ...(event.confirmation_token !== undefined ? { confirmation_token: event.confirmation_token } : {}),
    ...(event.job_id !== undefined ? { job_id: event.job_id } : {}),
    ...(event.egress !== undefined ? { egress: publicCloudEgress(event.egress, event.kind) } : {}),
  };
}

function publicCloudEgress(egress: CloudEgressManifest, kind: "cloud_fallback" | "provider_egress"): CloudEgressManifest {
  const copyItems = (items: NonNullable<CloudEgressManifest["attachments"]>) => items.map((item) => ({
    ...(item.request_id !== undefined ? { request_id: item.request_id } : {}),
    attachment_id: item.attachment_id,
    display_name: item.display_name,
    size_bytes: item.size_bytes,
    media_type: item.media_type,
    destination: item.destination,
    retention: item.retention,
    delivery: item.delivery,
    sha256: item.sha256,
  }));
  return {
    ...(egress.request_id !== undefined ? { request_id: egress.request_id } : {}),
    destination: egress.destination,
    retention: egress.retention,
    delivery: egress.delivery,
    provider: egress.provider,
    model: egress.model,
    ...(egress.attempt_id !== undefined ? { attempt_id: egress.attempt_id } : {}),
    ...(kind === "cloud_fallback" && egress.attachments !== undefined ? { attachments: copyItems(egress.attachments) } : {}),
    ...(kind === "provider_egress" && egress.manifests !== undefined ? { manifests: copyItems(egress.manifests) } : {}),
  };
}

/**
 * Lanza el `write_file` del visor de archivos con un id propio. La respuesta (ok,
 * aprobacion, busy o error) se reconoce por ese id; sin respuesta a tiempo se da por
 * fallido y se conserva el borrador: nunca se anuncia «guardado» sin tool.result ok.
 */
function startFileSave(id: ConversationId, path: string, content: string, approval?: FileSaveApproval, typedToken?: string): void {
  const requestId = `desktop-file-${uid()}`;
  useNexoStore.setState((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile ? { ...c.activeFile, saving: true, saved: false, saveRequestId: requestId, savingContent: content, saveApproval: null, saveError: null } : null })));
  setTimeout(() => {
    const file = useNexoStore.getState().conversationsById[id]?.activeFile;
    if (file?.saving && file.saveRequestId === requestId) {
      useNexoStore.setState((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile ? settleFileSave(c.activeFile, { saveError: { key: "timeout" } }) : null })));
    }
  }, FILE_SAVE_TIMEOUT_MS);
  try {
    getBridge()?.runTool(id, "write_file", { path, content }, approval?.approvalId, typedToken, approval?.turnId, requestId);
  } catch (error) {
    useNexoStore.setState((state) => updateConversation(state, id, (c) => ({ ...c, activeFile: c.activeFile ? settleFileSave(c.activeFile, { saveError: { key: "failed", detail: String(error) } }) : null })));
  }
}

function settleFileSave(file: ActiveFile, outcome: Partial<ActiveFile>): ActiveFile {
  return { ...file, saving: false, saveRequestId: undefined, savingContent: undefined, saveApproval: null, saveError: null, ...outcome };
}

/** Resuelve busy/error de la apertura o el guardado en el propio visor: no tocan el chat ni su envio pendiente. */
function reduceFileSignal(conversation: ConversationState, event: Extract<BridgeEvent, { type: "busy" | "error" }>): ConversationState | null {
  if (event.id === undefined) return null;
  const open = conversation.fileOpen;
  if (open && event.id === open.requestId) {
    return { ...conversation, fileOpen: null, fileOpenError: { path: open.path, ...(event.type === "error" ? { detail: event.message } : {}) } };
  }
  const file = conversation.activeFile;
  if (!file?.saving || !file.saveRequestId || event.id !== file.saveRequestId) return null;
  if (event.type === "busy") return { ...conversation, activeFile: settleFileSave(file, { saveError: { key: "busy" } }) };
  return { ...conversation, activeFile: settleFileSave(file, { saveError: { key: "failed", detail: event.message } }) };
}

const baseName = (path: string): string => path.split(/[\\/]/).pop() || path;

function reduceFileSaveResult(file: ActiveFile, event: Extract<BridgeEvent, { type: "tool.result" }>): ActiveFile {
  const result = event.result;
  if (result.status === "cancelled") return settleFileSave(file, { saveError: { key: "cancelled" } });
  if (result.requires_approval === true) {
    const strict = result.confirm_strict === true;
    if (typeof result.approval_id !== "string" || !event.turn_id || (strict && typeof result.confirmation_token !== "string")) return settleFileSave(file, { saveError: { key: "failed" } });
    // Se conserva savingContent: es lo que se escribira al aprobar, aunque el borrador siga igual.
    return { ...file, saving: false, saveRequestId: undefined, saveApproval: { approvalId: result.approval_id, turnId: event.turn_id, ...(strict ? { token: result.confirmation_token as string } : {}) } };
  }
  if (result.status !== "ok") return settleFileSave(file, { saveError: { key: "failed", ...(typeof result.blocked_reason === "string" ? { detail: result.blocked_reason } : {}) } });
  const written = file.savingContent ?? file.content;
  return settleFileSave(file, { originalContent: written, saved: true });
}

function updateConversation(state: NexoState, id: ConversationId, update: (conversation: ConversationState) => ConversationState): NexoState {
  const current = state.conversationsById[id];
  if (!current || state.conversationTombstones[id]) return state;
  return project({ ...state, conversationsById: { ...state.conversationsById, [id]: update(current) } });
}
function project(state: NexoState): NexoState {
  const conversation = activeConversation(state); if (!conversation) return { ...state, ...EMPTY_PROJECTION };
  const primary = conversation.scope?.primary_working_directory;
  return { ...state, workspace: typeof primary === "string" ? primary : state.workspace, conversationScope: conversation.scope, permissionMode: conversation.permissionMode, permissionWarning: conversation.permissionWarning, permissionDecisionMode: conversation.permissionDecisionMode, searchSuggestions: conversation.searchSuggestions, activeFile: conversation.activeFile, messages: conversation.messages, turnInFlight: conversation.turnInFlight, sendPending: conversation.sendPending, activeTurnId: conversation.activeTurnId, pendingApproval: conversation.pendingApproval, statusSnapshot: conversation.statusSnapshot, activities: conversation.activities, models: conversation.models, commands: conversation.commands };
}
function activeConversation(state: NexoState): ConversationState | null { return state.activeConversationId ? state.conversationsById[state.activeConversationId] ?? null : null; }
function defaultConversation(id: string, summary?: ConversationSummary): ConversationState { return { summary: summary ?? { conversation_id: id, title: "Nueva conversacion", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "", updated_at: "", archived_at: null }, messages: [], historyHydrated: false, turnInFlight: false, sendPending: false, activeTurnId: null, pendingApproval: null, statusSnapshot: null, attachments: {}, attachmentOrder: [], attachmentOperations: {}, attachmentExtractions: {}, models: [], catalogStatus: "idle", catalogError: null, pendingModelId: null, modelError: null, pendingEffort: null, effortError: null, commands: [], model: null, effort: summary?.reasoning_effort ?? null, scope: null, permissionMode: summary?.permission_mode ?? "ask", permissionWarning: null, permissionDecisionMode: null, searchSuggestions: [], authorizedPaths: [], activeFile: null, activities: [], lastPatchProposal: null, toolResults: [] }; }
/**
 * Un error sin turno ni operacion de adjunto, con el prefijo del tipo de peticion que emite el bridge
 * ("model.set:", "effort.set:", "model.list:"), es el rechazo de esa peticion. Al no haber optimismo,
 * revertir es descartar lo pendiente y dejar el rechazo visible. binding_sync_pending NO es rechazo:
 * el ajuste ya esta persistido (llega despues de model.changed / effort.changed).
 */
function rejectedSettingRequest(conversation: ConversationState, event: Extract<BridgeEvent, { type: "error" }>): ConversationState | null {
  if (event.turn_id || event.operation_id || event.code === "binding_sync_pending") return null;
  const message = event.message;
  const unavailable = message.startsWith("Servicio de modelos no disponible");
  if (conversation.pendingModelId != null && (message.startsWith("model.set:") || unavailable)) return { ...conversation, pendingModelId: null, modelError: message };
  if (conversation.pendingEffort != null && (message.startsWith("effort.set:") || unavailable)) return { ...conversation, pendingEffort: null, effortError: message };
  if (conversation.catalogStatus === "loading" && (message.startsWith("model.list:") || unavailable)) return { ...conversation, catalogStatus: "error", catalogError: message };
  return null;
}
/** Motivo guardado cuando el bridge responde `busy` (sin id correlacionable) a model.set/effort.set/model.list. */
export const SETTING_BUSY = "busy";
/**
 * El bridge responde `busy` a model.list/model.set/effort.set mientras la sesion tiene un turno, una
 * aprobacion o un cambio de bindings en curso, y no emite nada mas. Como el renderer no envia id, se
 * abandona lo pendiente de ESTA conversacion para que no quede atascado; si aun asi llegara
 * model.changed/effort.changed/model.catalog, esos eventos siguen confirmando.
 */
function releaseSettingRequestsOnBusy(conversation: ConversationState): ConversationState {
  if (conversation.pendingModelId == null && conversation.pendingEffort == null && conversation.catalogStatus !== "loading") return conversation;
  return {
    ...conversation,
    ...(conversation.pendingModelId != null ? { pendingModelId: null, modelError: SETTING_BUSY } : {}),
    ...(conversation.pendingEffort != null ? { pendingEffort: null, effortError: SETTING_BUSY } : {}),
    ...(conversation.catalogStatus === "loading" ? { catalogStatus: "error" as const, catalogError: SETTING_BUSY } : {}),
  };
}
function mergeSummary(current: ConversationState | undefined, summary: ConversationSummary): ConversationState { return current ? { ...current, summary, effort: summary.reasoning_effort, permissionMode: summary.permission_mode } : defaultConversation(summary.conversation_id, summary); }
function putAttachments(conversation: ConversationState, refs: AttachmentRef[]): ConversationState { const attachments = { ...conversation.attachments }; const order = [...conversation.attachmentOrder]; for (const ref of refs) { if (ref.conversation_id !== conversation.summary.conversation_id) continue; attachments[ref.attachment_id] = ref; if (!order.includes(ref.attachment_id)) order.push(ref.attachment_id); } return { ...conversation, attachments, attachmentOrder: order }; }
function completeAttachmentStage(conversation: ConversationState, operationId: string, attachments: AttachmentRef[]): ConversationState {
  const previous = conversation.attachmentOperations[operationId];
  if (previous?.finished) return conversation;
  const withAttachments = putAttachments(conversation, attachments);
  const completed: AttachmentOperationState = previous
    ? { ...previous, status: "completed", finished: true, percentage: 100, currentPercentage: 100, error: undefined, errorCode: undefined }
    : { itemIndex: Math.max(0, attachments.length - 1), itemCount: attachments.length, items: {}, bytesCopied: 0, totalBytes: null, percentage: 100, currentPercentage: 100, status: "completed", finished: true };
  return { ...withAttachments, attachmentOperations: { ...conversation.attachmentOperations, [operationId]: completed } };
}
function attachmentOperationId(conversation: ConversationState, event: Extract<BridgeEvent, { type: "error" }>): string | null {
  const operationId = event.operation_id;
  if (!operationId || event.turn_id) return null;
  return conversation.attachmentOperations[operationId] || operationId.startsWith("desktop-stage-") ? operationId : null;
}
function isAttachmentOperationId(conversation: ConversationState, operationId: string): boolean {
  return conversation.attachmentOperations[operationId] !== undefined || operationId.startsWith("desktop-stage-");
}
function reduceAttachmentError(conversation: ConversationState, operationId: string, event: Extract<BridgeEvent, { type: "error" }>): ConversationState {
  const previous = conversation.attachmentOperations[operationId];
  if (event.code === "already_completed" || previous?.finished) return conversation;
  const failed: AttachmentOperationState = {
    ...(previous ?? { itemIndex: 0, itemCount: 0, items: {}, bytesCopied: 0, totalBytes: null, percentage: null, currentPercentage: null }),
    status: event.code === "cancelled" ? "cancelled" : "failed",
    finished: true,
    error: event.message,
    ...(event.code ? { errorCode: event.code } : {}),
  };
  return { ...conversation, attachmentOperations: { ...conversation.attachmentOperations, [operationId]: failed } };
}
function reduceAttachmentProgress(conversation: ConversationState, operationId: string, progress: AttachmentProgress): ConversationState {
  const previous = conversation.attachmentOperations[operationId];
  if (previous?.finished || (previous && previous.itemCount !== progress.item_count)) return conversation;
  const totalBytes = progress.total_bytes ?? null;
  const bytesCopied = progress.completed_bytes ?? 0;
  const currentPercentage = totalBytes !== null && totalBytes > 0 ? Math.min(100, Math.max(0, bytesCopied / totalBytes * 100)) : progress.status === "completed" && totalBytes === 0 ? 100 : null;
  const item: AttachmentProgressItemState = { itemIndex: progress.item_index, ...(progress.name ? { displayName: progress.name } : {}), bytesCopied, totalBytes, percentage: currentPercentage, status: progress.status ?? "copying" };
  const items = { ...(previous?.items ?? {}), [progress.item_index]: item };
  const values = Object.values(items);
  const aggregateBytes = values.reduce((total, value) => total + value.bytesCopied, 0);
  const aggregateKnown = values.length === progress.item_count && values.every((value) => value.totalBytes !== null);
  const aggregateTotal = aggregateKnown ? values.reduce((total, value) => total + (value.totalBytes ?? 0), 0) : null;
  const percentage = aggregateTotal !== null && aggregateTotal > 0 ? Math.min(100, Math.max(0, aggregateBytes / aggregateTotal * 100)) : aggregateKnown && values.every((value) => value.status === "completed") ? 100 : null;
  const operation: AttachmentOperationState = { itemIndex: progress.item_index, itemCount: progress.item_count, items, bytesCopied: aggregateBytes, totalBytes: aggregateTotal, percentage, currentPercentage, status: progress.status ?? "copying", finished: false };
  return { ...conversation, attachmentOperations: { ...conversation.attachmentOperations, [operationId]: operation } };
}
function finishDisconnectedAttachmentOperations(operations: ConversationState["attachmentOperations"]): ConversationState["attachmentOperations"] {
  return Object.fromEntries(Object.entries(operations).map(([operationId, operation]) => [operationId, operation.finished ? operation : { ...operation, status: "failed" as const, finished: true, error: "La importacion se interrumpio al desconectarse el runtime.", errorCode: "runtime_disconnected" }]));
}
function storeAttachments(set: (fn: (state: NexoState) => NexoState) => void, id: string, refs: AttachmentRef[]): void { set((state) => updateConversation(state, id, (conversation) => putAttachments(conversation, refs))); }
function validAttachmentIds(conversation: ConversationState | undefined, values: string[]): string[] { if (!conversation || values.length > MAX_ATTACHMENT_IDS) return []; return [...new Set(values)].filter((id) => typeof id === "string" && id.length > 0 && conversation.attachments[id] !== undefined); }
const MAX_PHASES = 200;
function updateTurn(messages: ChatMessage[], turnId: string, fn: (message: AssistantMessage) => AssistantMessage): ChatMessage[] { return messages.map((message) => message.kind === "assistant" && message.turnId === turnId ? fn(message) : message); }
function updateStreamingTurn(messages: ChatMessage[], turnId: string, fn: (message: AssistantMessage) => AssistantMessage): ChatMessage[] { return updateTurn(messages, turnId, (message) => message.streaming ? fn(message) : message); }
function restoreHistory(messages: Array<{ role: "user" | "assistant"; content: string; attachment_refs?: AttachmentRef[] }>): ChatMessage[] { return messages.map((message, index) => message.role === "user" ? { kind: "user", id: `history-user-${index}`, text: message.content, attachment_refs: message.attachment_refs ?? [], createdAt: index } : { kind: "assistant", id: `history-assistant-${index}`, turnId: `history-${index}`, draftSeq: 0, draftText: "", finalText: message.content, status: "ok", streaming: false, abandoned: false, phase: null, createdAt: index, phases: [], startedAt: index, endedAt: null }); }
function isRestoredHistory(message: ChatMessage): boolean { return message.id.startsWith("history-"); }
function runtimeFromTurn(status: TurnStatus): RuntimeStatus { return status === "error" ? "failed" : status === "cancelled" ? "interrupted" : status === "awaiting_approval" ? "awaiting_approval" : "idle"; }
function statusSummary(summary: ConversationSummary, status: RuntimeStatus): ConversationSummary { return { ...summary, runtime_status: status, queued_position: status === "queued" ? summary.queued_position : null }; }
function clampParallelism(value: number): number { return Number.isInteger(value) && value >= 1 && value <= 8 ? value : 1; }
// Acepta el handshake 0.5 (requests/events en la raiz) y el 0.7 (bloque core + features opcionales).
function hasEssentialCapabilities(value: Record<string, unknown>): boolean { const core = value.core && typeof value.core === "object" ? value.core as Record<string, unknown> : value; const requests = core.requests; const events = core.events; return value.streaming === true && value.network === false && typeof value.processing === "string" && Array.isArray(requests) && Array.isArray(events) && REQUEST_TYPES.every((type) => requests.includes(type)) && CORE_EVENT_TYPES.every((type) => events.includes(type)); }
function uid(): string { try { return crypto.randomUUID(); } catch { return `${Date.now()}-${Math.random()}`; } }
