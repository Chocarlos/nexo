// Documento y operaciones propios de Memoria; el panel global no es su editor.
import { create } from "zustand";
import type { BridgeEvent } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { isAuthorizedPath, normalizePath, useNexoStore, type ActiveFile } from "../store";

export const INSTRUCTIONS_TIMEOUT_MS = 30_000;
export const INSTRUCTIONS_APPROVAL_TIMEOUT_MS = 300_000;
type Action = "search" | "read" | "save";
type ErrorKey = "loadError" | "searchFailed" | "readFailed" | "saveFailed" | "operationBusy" | "operationCancelled" | "operationDisconnected" | "operationTimeout" | "operationUnavailable" | "operationNoResult";
type ToolApproval = { id: string; turnId: string; token?: string; content: string; cancelOperationId?: string };
export interface InstructionDocument {
  file: ActiveFile | null;
  ownedPath: string | null;
  phase: "idle" | "searching" | "opening" | "saving" | "awaitingApproval" | "saved" | "failed";
  error: { key: ErrorKey; detail?: string } | null;
  retry: Action | null;
  approval: ToolApproval | null;
}
export const EMPTY_DOCUMENT: InstructionDocument = { file: null, ownedPath: null, phase: "idle", error: null, retry: null, approval: null };
export const useInstructionsStore = create<{ documents: Record<string, InstructionDocument> }>(() => ({ documents: {} }));
const documentFor = (id: string): InstructionDocument => useInstructionsStore.getState().documents[id] ?? EMPTY_DOCUMENT;
function patch(id: string, value: Partial<InstructionDocument>): void {
  useInstructionsStore.setState((state) => ({ documents: { ...state.documents, [id]: { ...(state.documents[id] ?? EMPTY_DOCUMENT), ...value } } }));
}

export const isNexoFile = (path: string): boolean => normalizePath(path).split("/").pop()?.toLowerCase() === "nexo.md";
export function pickNexoFile(paths: readonly string[]): string | null {
  const depth = (path: string) => normalizePath(path).split("/").filter(Boolean).length;
  return paths.filter(isNexoFile).sort((a, b) => depth(a) - depth(b) || a.localeCompare(b))[0] ?? null;
}
export function instructionsConversationBusy(id: string): boolean {
  const conversation = useNexoStore.getState().conversationsById[id];
  return !conversation || conversation.turnInFlight || conversation.sendPending || conversation.pendingApproval !== null
    || ["running", "queued", "awaiting_approval", "awaiting_user_decision"].includes(conversation.summary.runtime_status);
}

// El IPC 0.5 crea el request ID en main: se aprende del primer ack desktop-tool
// de la conversación libre y su running/queued posterior. No hay vínculo explícito
// request→operation en ese ack. Resultados ajenos y peticiones retiradas se ignoran.
const operations = new Map<string, { stop: () => void; cancel: () => void }>();
export function disposeInstructionsOperations(): void {
  for (const operation of operations.values()) operation.stop();
  operations.clear();
}

function run(id: string, action: Action, path?: string, approval?: ToolApproval): void {
  if (operations.has(id)) return;
  const bridge = getBridge();
  const initial = documentFor(id);
  const failBeforeStart = (key: ErrorKey) => patch(id, { phase: "failed", error: { key }, retry: action, approval: approval ?? initial.approval });
  if (!bridge?.onEvent || !bridge.onSidecarState || useNexoStore.getState().sidecarState !== "ready") { failBeforeStart("operationUnavailable"); return; }
  if (instructionsConversationBusy(id) && (!approval || useNexoStore.getState().conversationsById[id]?.summary.runtime_status !== "awaiting_approval")) { failBeforeStart("operationBusy"); return; }
  const conversation = useNexoStore.getState().conversationsById[id];
  if (action !== "search" && (!path || !conversation || !isAuthorizedPath(conversation.authorizedPaths, path))) { failBeforeStart(action === "read" ? "readFailed" : "saveFailed"); return; }
  if (action === "save" && (!initial.file?.editable || initial.file.content === initial.file.originalContent)) return;
  const content = approval?.content ?? initial.file?.content ?? "";
  const name = action === "search" ? "search_files" : action === "read" ? "read_file" : "write_file";
  const args = action === "search" ? { query: "NEXO.md", mode: "name_path", max_results: 10, time_budget: 0.4 }
    : action === "read" ? { path, max_chars: 200_000 } : { path, content };
  if (path) patch(id, { ownedPath: path });
  patch(id, { phase: action === "search" ? "searching" : action === "read" ? "opening" : "saving", error: null, retry: null, approval: null });

  const requestId = `desktop-tool-${globalThis.crypto.randomUUID()}`;
  let operationId: string | undefined;
  let nextPath: string | undefined;
  let pendingApproval = approval ?? null;
  let receivedResult = false;
  let stopped = false;
  let timer: ReturnType<typeof setTimeout>;
  let offEvent = () => {};
  let offSidecar = () => {};
  let offStore = () => {};
  const stop = (): void => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    offEvent(); offSidecar(); offStore();
    operations.delete(id);
  };
  const fail = (key: ErrorKey, detail?: string): void => {
    stop();
    patch(id, { phase: "failed", error: { key, ...(detail ? { detail } : {}) }, retry: action,
      approval: pendingApproval ? { ...pendingApproval, ...(operationId ? { cancelOperationId: operationId } : {}) } : null });
  };
  const expire = (): void => {
    // Un timeout de escritura no prueba que nada se haya escrito: se conserva el
    // borrador y nunca se anuncia Guardado sin tool.result(ok).
    const cancelId = operationId ?? pendingApproval?.turnId;
    if (cancelId) {
      try {
        bridge.cancel(id, cancelId);
        if (pendingApproval && pendingApproval.turnId !== cancelId) bridge.cancel(id, pendingApproval.turnId);
      } catch { /* La identidad queda disponible para volver a rechazar. */ }
    }
    fail("operationTimeout");
  };
  const armTimeout = (ms: number): void => { clearTimeout(timer); timer = setTimeout(expire, ms); };
  const matchesOperation = (op?: string, turn?: string): boolean => !!operationId && (op === operationId || turn === operationId);
  const reject = (): void => {
    const cancelId = operationId ?? pendingApproval?.turnId;
    if (!cancelId) return;
    try {
      bridge.cancel(id, cancelId);
      if (pendingApproval && pendingApproval.turnId !== cancelId) bridge.cancel(id, pendingApproval.turnId);
    }
    catch (error) { fail("operationCancelled", String(error)); }
  };
  operations.set(id, { stop, cancel: reject });
  armTimeout(INSTRUCTIONS_TIMEOUT_MS);
  offEvent = bridge.onEvent((event: BridgeEvent) => {
    if (!stopped && event.type === "error" && event.conversation_id === undefined && event.id !== undefined && event.id === requestId) {
      fail(action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed", event.message);
      return;
    }
    if (stopped || !("conversation_id" in event) || event.conversation_id !== id) return;
    if (event.type === "ack" && event.id === requestId) {
      operationId = event.operation_id;
      return;
    }
    if (event.type === "busy") {
      if (event.id === requestId) fail("operationBusy");
      return;
    }
    if (event.type === "error") {
      const anonymous = event.id === undefined && !event.operation_id && !event.turn_id;
      if ((event.id !== undefined && event.id === requestId) || matchesOperation(event.operation_id, event.turn_id) || anonymous) fail(action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed", event.message);
      return;
    }
    if (event.type === "runtime.status") {
      if (!event.operation_id && !event.turn_id && (event.status === "failed" || event.status === "interrupted")) {
        fail(event.status === "interrupted" ? "operationCancelled" : action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed");
        return;
      }
      if (!matchesOperation(event.operation_id, event.turn_id)) return;
      if (event.status === "failed") fail(action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed");
      else if (event.status === "interrupted") fail("operationCancelled");
      else if (event.status === "idle" && nextPath) {
        const target = nextPath;
        stop();
        run(id, "read", target);
      } else if (event.status === "idle" && !receivedResult) fail("operationNoResult");
      return;
    }
    if (event.type === "turn.end" && matchesOperation(undefined, event.turn_id) && (event.status === "error" || event.status === "cancelled")) { fail(event.status === "cancelled" ? "operationCancelled" : "saveFailed"); return; }
    if (event.type === "activity" && event.kind === "cancel" && event.payload.operation_id === operationId && event.payload.status === "approval_revoked") { fail("operationCancelled"); return; }
    if (event.type !== "tool.result" || requestId === undefined || event.id !== requestId || event.name !== name || receivedResult) return;
    receivedResult = true;
    const result = event.result;
    const artifacts = result.artifacts && typeof result.artifacts === "object" && !Array.isArray(result.artifacts) ? result.artifacts as Record<string, unknown> : {};
    if (result.status === "cancelled") { fail("operationCancelled"); return; }
    if (action === "save" && result.requires_approval === true) {
      if (typeof result.approval_id !== "string" || !event.turn_id || (result.confirm_strict === true && typeof result.confirmation_token !== "string")) { fail("saveFailed"); return; }
      operationId ??= event.turn_id;
      pendingApproval = { id: result.approval_id, turnId: event.turn_id, content, ...(result.confirm_strict === true ? { token: result.confirmation_token as string } : {}) };
      patch(id, { phase: "awaitingApproval", approval: pendingApproval });
      armTimeout(INSTRUCTIONS_APPROVAL_TIMEOUT_MS);
      return;
    }
    if (result.status !== "ok") { fail(action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed", typeof result.blocked_reason === "string" ? result.blocked_reason : undefined); return; }
    if (action === "search") {
      if (!Array.isArray(artifacts.results)) { fail("searchFailed"); return; }
      const paths = artifacts.results.map((item) => item && typeof item === "object" ? (item as Record<string, unknown>).path : undefined).filter((item): item is string => typeof item === "string");
      const target = pickNexoFile(paths);
      if (!target) { fail("loadError"); return; }
      nextPath = target;
      patch(id, { phase: "opening", ownedPath: target });
      // El resultado demuestra la búsqueda; solo su terminal permite lanzar read.
      return;
    }
    if (action === "read") {
      if (typeof result.output !== "string" || typeof artifacts.path !== "string" || normalizePath(artifacts.path) !== normalizePath(path!)) { fail("readFailed"); return; }
      stop();
      patch(id, { phase: "idle", file: { path: artifacts.path, content: result.output, originalContent: result.output, editable: artifacts.extractor === "text", extractor: String(artifacts.extractor ?? "unknown"), saving: false } });
    } else {
      stop();
      patch(id, { phase: "saved", approval: null, file: { ...initial.file!, content, originalContent: content, saving: false } });
    }
  });
  offSidecar = bridge.onSidecarState((state) => { if (state !== "ready" && !stopped) fail("operationDisconnected"); });
  offStore = useNexoStore.subscribe((state) => { if (state.sidecarState !== "ready" && !stopped) fail("operationDisconnected"); });
  try {
    bridge.runTool(id, name, args, approval?.id, approval?.token, approval?.turnId, requestId);
  } catch (error) { fail(action === "search" ? "searchFailed" : action === "read" ? "readFailed" : "saveFailed", String(error)); }
  // Conserva el listener al navegar a otra pantalla: así recibe cancelación,
  // desconexión y el timeout de una aprobación sin perder el documento.
}

export const findInstructions = (id: string): void => run(id, "search");
export const saveInstructions = (id: string): void => run(id, "save", documentFor(id).file?.path);
export function retryInstructions(id: string): void {
  const document = documentFor(id);
  if (document.retry === "read" && document.ownedPath) run(id, "read", document.ownedPath);
  else if (document.retry !== "save") findInstructions(id);
  // Una escritura se reintenta exclusivamente tras otro ConfirmDialog.
}
export function updateInstructions(id: string, content: string): void {
  const document = documentFor(id);
  if (!operations.has(id) && document.file?.editable) patch(id, { file: { ...document.file, content }, phase: "idle", error: null, retry: null });
}
export function approveInstructions(id: string): void {
  const approval = documentFor(id).approval;
  if (!approval) return;
  operations.get(id)?.stop();
  run(id, "save", documentFor(id).file?.path, approval);
}
export function cancelInstructionsApproval(id: string): void {
  const operation = operations.get(id);
  if (operation) operation.cancel();
  else {
    const approval = documentFor(id).approval;
    if (approval) {
      try {
        getBridge()?.cancel(id, approval.cancelOperationId ?? approval.turnId);
        if (approval.cancelOperationId && approval.cancelOperationId !== approval.turnId) getBridge()?.cancel(id, approval.turnId);
      }
      catch (error) { patch(id, { error: { key: "operationCancelled", detail: String(error) } }); }
    }
  }
}
