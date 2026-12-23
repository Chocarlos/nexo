import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AttachmentRef, BridgeEvent, ConversationSummary } from "../shared/protocol";
import type { NexoBridgeApi } from "./bridge";
import { useNexoStore, type AssistantMessage } from "./store";

const summary = (id: string, runtime_status: ConversationSummary["runtime_status"] = "idle", project_id: string | null = null): ConversationSummary => ({
  conversation_id: id, title: id.toUpperCase(), project_id, primary_working_directory: null,
  permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status,
  queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: `2026-01-01T00:00:0${id === "a" ? "1" : "2"}Z`, archived_at: null,
});

function reset(): void {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], turnInFlight: false, sendPending: false, activeTurnId: null, pendingApproval: null, statusSnapshot: null, conversationScope: null, permissionMode: "ask", permissionWarning: null, permissionDecisionMode: null, searchSuggestions: [], activeFile: null, activities: [], toasts: [], logs: [], models: [], commands: [], parallelism: 1, conversationSearch: "", credentials: [] });
  delete (window as unknown as { nexo?: NexoBridgeApi }).nexo;
  apply({ type: "conversation.catalog", conversations: [summary("a"), summary("b")], active_conversation_id: "a" });
}

it("conserva identidad de respuestas auxiliares aunque no sean filas del chat", () => {
  reset();
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
  useNexoStore.getState().applyEvent({ type: "tool.result", conversation_id: "a", id: "desktop-tool-own", name: "read_file", result: { status: "ok", output: "x" } });
  expect(useNexoStore.getState().conversationsById.a.activities.at(-1)?.requestId).toBe("desktop-tool-own");
});

it.each(["busy", "error"] as const)("%s de una consulta de grafo no termina el envio del chat", (type) => {
  reset();
  const store = useNexoStore.getState();
  store.applyEvent({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
  useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, sendPending: true } } }));
  store.applyEvent(type === "busy" ? { type, id: "desktop-graph-own", conversation_id: "a" } : { type, id: "desktop-graph-own", conversation_id: "a", message: "graph failed" });
  const conversation = useNexoStore.getState().conversationsById.a;
  expect(conversation.sendPending).toBe(true);
  expect(conversation.messages).toHaveLength(0);
});
function apply(event: BridgeEvent): void { useNexoStore.getState().applyEvent(event); }
function installBridge(overrides: Partial<NexoBridgeApi> = {}): NexoBridgeApi {
  const noop = () => undefined;
  const api: NexoBridgeApi = {
    sendChat: noop, approve: noop, reject: noop, cancel: noop, requestStatus: noop, listConversations: noop,
    createConversation: noop, activateConversation: noop, requestConversation: noop, renameConversation: noop,
    archiveConversation: noop, restoreConversation: noop, deleteConversation: noop, listModels: noop, setModel: noop,
    setEffort: noop, listCommands: noop, listCredentials: noop, setCredential: noop, deleteCredential: noop, setParallelism: noop, removeAttachment: noop, cancelAttachment: noop,
    getAttachmentThumbnail: async () => ({ mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" }),
    openAttachment: noop, revealAttachment: noop, requestAttachmentExtraction: noop, setPermission: noop, addWorkingDirectory: noop, openAsProject: noop,
    runTool: () => "desktop-tool-test", cancelSearch: noop, onEvent: () => noop, onSidecarState: () => noop,
    stagePickedFiles: async () => [], stageDroppedFiles: async () => [], stageClipboardImage: async () => [],
    pickWorkspace: async () => null, getWorkspace: async () => null, pickDirectory: async () => null, ...overrides,
  };
  (window as unknown as { nexo: NexoBridgeApi }).nexo = api; return api;
}
function attachment(conversationId: string, id: string): AttachmentRef {
  return { attachment_id: id, conversation_id: conversationId, display_name: `${id}.txt`, mime_type: "text/plain", size_bytes: 4, sha256: "a".repeat(64), source: "picker", extraction_status: "ready", created_at: "2026-01-01T00:00:00Z" };
}

describe("store multi-conversacion", () => {
  beforeEach(reset);

  it("lecturas del agente se muestran en su turno y las del panel quedan separadas", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "agent-turn" });
    apply({ type: "tool.result", conversation_id: "a", turn_id: "agent-turn", name: "read_file", result: { status: "ok", args: { path: "app.py" }, duration_ms: 5 } });
    apply({ type: "tool.result", id: "panel-read", conversation_id: "a", turn_id: "agent-turn", name: "read_file", result: { status: "ok" } });
    const results = useNexoStore.getState().conversationsById.a.toolResults;
    expect(results).toHaveLength(1);
    expect(results?.[0].result.args).toEqual({ path: "app.py" });
  });

  it("MissionMode se guarda por conversacion y solo se envia si fue negociado", () => {
    const sendChat = vi.fn(); installBridge({ sendChat });
    useNexoStore.getState().setMissionMode("BUILD");
    useNexoStore.setState({ capabilities: { features: { mission_mode: 1 } } as never });
    useNexoStore.getState().sendChat("primero");
    expect(sendChat).toHaveBeenLastCalledWith("a", "primero", [], "BUILD");
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    useNexoStore.getState().sendChat("segundo");
    expect(sendChat).toHaveBeenLastCalledWith("b", "segundo", []);
    expect(useNexoStore.getState().conversationsById.a.selectedMissionMode).toBe("BUILD");
    useNexoStore.getState().setMissionMode("REVIEW");
    useNexoStore.setState({ capabilities: { features: {} } as never });
    useNexoStore.getState().sendChat("legacy");
    expect(sendChat).toHaveBeenLastCalledWith("b", "legacy", []);
  });

  it("conserva y limpia la búsqueda global al cambiar la conversación activa", () => {
    useNexoStore.getState().setConversationSearch("cola");
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    expect(useNexoStore.getState().activeConversationId).toBe("b");
    expect(useNexoStore.getState().conversationSearch).toBe("cola");
    useNexoStore.getState().setConversationSearch("");
    expect(useNexoStore.getState().conversationSearch).toBe("");
    expect(useNexoStore.getState().conversationOrder).toEqual(["a", "b"]);
  });

  it("demultiplexa tokens, approval e historial sin cross-talk", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "token", conversation_id: "a", turn_id: "t1", draft_seq: 0, text: "A" });
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    apply({ type: "turn.start", conversation_id: "b", turn_id: "t1" });
    apply({ type: "token", conversation_id: "b", turn_id: "t1", draft_seq: 0, text: "B" });
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Aprobar A" });
    apply({ type: "conversation.history", conversation_id: "b", messages: [{ role: "assistant", content: "no reemplaza streaming" }] });
    expect(useNexoStore.getState().messages.at(-1)).toMatchObject({ draftText: "B" });
    expect(useNexoStore.getState().pendingApproval).toBeNull();
    expect(useNexoStore.getState().conversationsById.a.pendingApproval?.summary).toBe("Aprobar A");
  });

  it("crear B espera conversation.active y A sigue corriendo en segundo plano", () => {
    const createConversation = vi.fn(); installBridge({ createConversation });
    apply({ type: "turn.start", conversation_id: "a", turn_id: "ta" });
    useNexoStore.getState().createConversation();
    expect(useNexoStore.getState().activeConversationId).toBe("a");
    apply({ type: "conversation.changed", conversation_id: "new", conversation: summary("new"), change: "active" });
    apply({ type: "token", conversation_id: "a", turn_id: "ta", draft_seq: 0, text: "fondo" });
    expect(createConversation).toHaveBeenCalledOnce();
    expect(useNexoStore.getState().activeConversationId).toBe("new");
    expect(useNexoStore.getState().conversationsById.a.messages.at(-1)).toMatchObject({ draftText: "fondo" });
    expect(useNexoStore.getState().messages).toEqual([]);
  });

  it("acepta attachment-only por ID sin inventar burbuja ni aceptar rutas legacy", () => {
    const sendChat = vi.fn(); installBridge({ sendChat });
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-1")] });
    useNexoStore.getState().sendChat("", ["att-1"]);
    expect(sendChat).toHaveBeenCalledWith("a", "", ["att-1"]); expect(useNexoStore.getState().messages.at(-1)).toMatchObject({ kind: "user", text: "", attachment_refs: [{ attachment_id: "att-1" }] });
    sendChat.mockClear(); useNexoStore.getState().sendChat("", ["C:\\secreto.txt"]); expect(sendChat).not.toHaveBeenCalled();
  });

  it("stage capturado no contamina la activa ni admite ref de otra conversacion", async () => {
    let resolve!: (refs: AttachmentRef[]) => void;
    installBridge({ stagePickedFiles: () => new Promise((done) => { resolve = done; }) });
    const pending = useNexoStore.getState().attachFiles(); apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    resolve([attachment("a", "att-a"), attachment("b", "att-b")]); expect(await pending).toEqual([]);
    expect(useNexoStore.getState().conversationsById.a.attachments["att-a"]).toBeTruthy();
    expect(useNexoStore.getState().conversationsById.a.attachments["att-b"]).toBeUndefined();
    expect(useNexoStore.getState().conversationsById.b.attachments["att-a"]).toBeUndefined();
  });

  it("solicita extraccion solo para un adjunto registrado de la activa", () => {
    const requestAttachmentExtraction = vi.fn(); installBridge({ requestAttachmentExtraction });
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    const request = useNexoStore.getState().requestAttachmentExtraction;
    request("att-a");
    expect(requestAttachmentExtraction).toHaveBeenCalledWith("a", "att-a");
    request("unknown"); request("C:\\secret.txt"); request("constructor"); request("__proto__");
    useNexoStore.getState().activateConversation("b"); request("att-a");
    useNexoStore.setState({ activeConversationId: null }); request("att-a");
    expect(requestAttachmentExtraction).toHaveBeenCalledTimes(1);
  });

  it.each(["extracted", "truncated", "metadata_only", "unsupported", "failed"])("conserva el resultado real %s y la redaccion sin inventar texto", (status) => {
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    const extraction = { status, text: "Texto [REDACTED]", display_name: "manual.txt", mime_type: "text/plain", size_bytes: 4, extractor: "text", degraded: status !== "extracted", degraded_reason: "Detalle [REDACTED]", warnings: ["Aviso [REDACTED]"] };
    apply({ type: "attachment.extraction.result", conversation_id: "a", id: "extract", attachment_id: "att-a", extraction });
    expect(useNexoStore.getState().conversationsById.a.attachmentExtractions?.["att-a"]).toEqual(extraction);
    expect(useNexoStore.getState().messages).toEqual([]);
  });

  it("separa resultados por conversacion incluso con el mismo ID y descarta desconocidos", () => {
    for (const id of ["a", "b"]) apply({ type: "attachment.staged", id: `stage-${id}`, operation_id: `stage-${id}`, conversation_id: id, attachments: [attachment(id, "same")] });
    useNexoStore.getState().activateConversation("b");
    apply({ type: "attachment.extraction.result", conversation_id: "a", id: "extract-a", attachment_id: "same", extraction: { status: "extracted", text: "Texto A" } });
    apply({ type: "attachment.extraction.result", conversation_id: "b", id: "extract-b", attachment_id: "same", extraction: { status: "extracted", text: "Texto B" } });
    for (const attachmentId of ["unknown", "constructor", "__proto__"]) apply({ type: "attachment.extraction.result", conversation_id: "b", id: "invalid", attachment_id: attachmentId, extraction: { text: "fantasma" } });
    const state = useNexoStore.getState();
    expect(state.activeConversationId).toBe("b");
    expect(state.conversationsById.a.attachmentExtractions).toEqual({ same: { status: "extracted", text: "Texto A" } });
    expect(state.conversationsById.b.attachmentExtractions).toEqual({ same: { status: "extracted", text: "Texto B" } });
    apply({ type: "attachment.extraction.result", conversation_id: "a", id: "extract-a2", attachment_id: "same", extraction: { text: "Resultado nuevo" } });
    expect(useNexoStore.getState().conversationsById.a.attachmentExtractions?.same).toEqual({ text: "Resultado nuevo" });
    expect(useNexoStore.getState().conversationsById.b.attachmentExtractions?.same.text).toBe("Texto B");
  });

  it("limpia extracciones al retirar adjuntos o borrar conversaciones y descarta resultados tardios", () => {
    const requestAttachmentExtraction = vi.fn(); installBridge({ requestAttachmentExtraction });
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    const result: BridgeEvent = { type: "attachment.extraction.result", conversation_id: "a", id: "extract", attachment_id: "att-a", extraction: { text: "Texto A" } };
    apply(result);
    apply({ type: "attachment.removed", conversation_id: "a", id: "remove", attachment_id: "att-a" });
    apply(result);
    useNexoStore.getState().requestAttachmentExtraction("att-a");
    expect(requestAttachmentExtraction).not.toHaveBeenCalled();
    expect(useNexoStore.getState().conversationsById.a.attachmentExtractions).toEqual({});
    apply({ type: "attachment.staged", id: "op2", operation_id: "op2", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    apply(result);
    apply({ type: "conversation.deleted", conversation_id: "a", deleted_conversation_id: "a" });
    apply(result);
    expect(useNexoStore.getState().conversationsById.a).toBeUndefined();
  });

  it("un error de consulta conserva el resultado previo y llega a la conversacion correspondiente", () => {
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    const extraction = { status: "extracted", text: "Texto [REDACTED]" };
    apply({ type: "attachment.extraction.result", conversation_id: "a", id: "extract", attachment_id: "att-a", extraction });
    useNexoStore.getState().activateConversation("b");
    apply({ type: "error", conversation_id: "a", id: "extract-failed", message: "attachment.extraction: ValueError" });
    expect(useNexoStore.getState().conversationsById.a.attachmentExtractions?.["att-a"]).toEqual(extraction);
    expect(useNexoStore.getState().conversationsById.a.messages.at(-1)).toMatchObject({ kind: "error", text: "attachment.extraction: ValueError" });
    expect(useNexoStore.getState().messages).toEqual([]);
  });

  it("open/reveal/thumbnail solo usan IDs registrados de la activa", async () => {
    const openAttachment = vi.fn(); const revealAttachment = vi.fn(); const getAttachmentThumbnail = vi.fn(async () => ({ mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" }));
    installBridge({ openAttachment, revealAttachment, getAttachmentThumbnail });
    apply({ type: "attachment.staged", id: "op", operation_id: "op", conversation_id: "a", attachments: [attachment("a", "att-a")] });
    useNexoStore.getState().openAttachment("att-a"); useNexoStore.getState().revealAttachment("att-a"); await useNexoStore.getState().getAttachmentThumbnail("att-a");
    expect(openAttachment).toHaveBeenCalledWith("a", "att-a"); expect(revealAttachment).toHaveBeenCalledWith("a", "att-a"); expect(getAttachmentThumbnail).toHaveBeenCalledWith("a", "att-a", 512);
    useNexoStore.getState().openAttachment("C:\\secret.txt"); expect(openAttachment).toHaveBeenCalledTimes(1);
  });

  it("delete exige la frase exacta y updated_at, pero ya no bloquea la abierta ni la que trabaja", () => {
    const deleteConversation = vi.fn(); installBridge({ deleteConversation });
    // "a" es la abierta: aunque este en marcha, en cola o esperando aprobacion, el motor detiene su trabajo y pasa la activa.
    expect(useNexoStore.getState().activeConversationId).toBe("a");
    for (const status of ["running", "queued", "awaiting_approval", "idle"] as const) {
      apply({ type: "runtime.status", conversation_id: "a", status });
      expect(useNexoStore.getState().deleteConversation("a", "a")).toBe(false);
      expect(useNexoStore.getState().deleteConversation("a", "borrar b")).toBe(false);
      expect(useNexoStore.getState().deleteConversation("a", "borrar a")).toBe(true);
    }
    expect(deleteConversation).toHaveBeenCalledTimes(4);
    expect(deleteConversation).toHaveBeenLastCalledWith("a", "borrar a", summary("a").updated_at);
    expect(useNexoStore.getState().deleteConversation("fantasma", "borrar fantasma")).toBe(false);
    expect(deleteConversation).toHaveBeenCalledTimes(4);
  });

  it("si el motor no logra detener la conversacion a tiempo, avisa con un toast acentuado y no ensucia el chat", () => {
    const before = useNexoStore.getState().conversationsById.a.messages.length;
    apply({ type: "error", conversation_id: "a", id: 7, code: "delete_work_pending", message: "La conversacion sigue trabajando; se pidio detenerla." });
    const state = useNexoStore.getState();
    expect(state.toasts.at(-1)).toMatchObject({ kind: "error", text: expect.stringContaining("La conversación sigue trabajando") });
    expect(state.toasts.at(-1)?.text).toContain("No se borró nada");
    expect(state.conversationsById.a.messages).toHaveLength(before);
  });

  it("al borrar la abierta, deleted + changed(active) dejan como activa la que elige el motor", () => {
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "created" });
    expect(useNexoStore.getState().activeConversationId).toBe("a");
    apply({ type: "conversation.deleted", conversation_id: "a", deleted_conversation_id: "a" });
    expect(useNexoStore.getState().activeConversationId).toBeNull();
    expect(useNexoStore.getState().conversationOrder).toEqual(["b"]);
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    expect(useNexoStore.getState().activeConversationId).toBe("b");
  });

  it("no activa una conversacion archivada ni cambia la proyeccion optimista", () => {
    const activateConversation = vi.fn(); installBridge({ activateConversation });
    apply({ type: "conversation.catalog", conversations: [summary("a"), { ...summary("b"), archived_at: "2026-01-03T00:00:00Z" }], active_conversation_id: "a" });
    useNexoStore.getState().activateConversation("b");
    expect(useNexoStore.getState().activeConversationId).toBe("a");
    expect(activateConversation).not.toHaveBeenCalled();
  });

  it("proyecta progreso batch, porcentaje e indeterminado sin cross-talk", () => {
    apply({ type: "attachment.progress", id: "op", operation_id: "op", conversation_id: "a", progress: { item_index: 0, item_count: 2, name: "one.bin", completed_bytes: 50, total_bytes: 100, status: "copying" } });
    apply({ type: "attachment.progress", id: "op", operation_id: "op", conversation_id: "a", progress: { item_index: 1, item_count: 2, name: "two.bin", completed_bytes: 25, total_bytes: 50, status: "extracting" } });
    const a = useNexoStore.getState().conversationsById.a.attachmentOperations.op;
    expect(a).toMatchObject({ itemIndex: 1, itemCount: 2, bytesCopied: 75, totalBytes: 150, percentage: 50, currentPercentage: 50, status: "extracting" });
    expect(Object.keys(a.items)).toEqual(["0", "1"]);
    apply({ type: "attachment.progress", id: "op", operation_id: "op", conversation_id: "b", progress: { item_index: 0, item_count: 1, name: "private.bin", status: "copying" } });
    expect(useNexoStore.getState().conversationsById.b.attachmentOperations.op).toMatchObject({ bytesCopied: 0, totalBytes: null, percentage: null, currentPercentage: null });
    expect(useNexoStore.getState().conversationsById.a.attachmentOperations.op).toBe(a);
  });

  it("modelo cambia solo su slice y parallelism.change es global 1..8", () => {
    const setModel = vi.fn(); const setParallelism = vi.fn(); installBridge({ setModel, setParallelism });
    apply({ type: "model.changed", conversation_id: "a", model: { target_id: "local", provider: "ollama", model: "qwen", display_name: "Local", origin: "configured", scope: "local", ready: true, capabilities: [] } });
    expect(useNexoStore.getState().conversationsById.a.summary.model_target_id).toBe("local");
    expect(useNexoStore.getState().conversationsById.b.summary.model_target_id).toBe("auto");
    useNexoStore.getState().setModel("a", "auto"); expect(setModel).toHaveBeenCalledWith("a", "auto");
    useNexoStore.getState().setParallelism(8); expect(setParallelism).toHaveBeenCalledWith(8);
    expect(useNexoStore.getState().parallelism).toBe(1);
    apply({ type: "parallelism.changed", parallelism: 8 }); expect(useNexoStore.getState().parallelism).toBe(8);
  });

  it("replay y terminal tardio preservan invariantes", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "same" }); apply({ type: "turn.start", conversation_id: "a", turn_id: "same" });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "same", status: "ok" }); apply({ type: "token", conversation_id: "a", turn_id: "same", draft_seq: 0, text: "tarde" });
    expect(useNexoStore.getState().messages.filter((message) => message.kind === "assistant")).toHaveLength(1);
    expect(useNexoStore.getState().messages.at(-1)).toMatchObject({ draftText: "", streaming: false });
  });

  it("historial conserva multiples attachment_refs publicas tras reconnect", () => {
    const refs = [attachment("a", "one"), attachment("a", "two")];
    useNexoStore.getState().setSidecarState("reconnecting"); useNexoStore.getState().setSidecarState("ready");
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "", attachment_refs: refs }] });
    expect(useNexoStore.getState().messages[0]).toMatchObject({ kind: "user", text: "", attachment_refs: [{ attachment_id: "one" }, { attachment_id: "two" }] });
    expect(Object.keys(useNexoStore.getState().conversationsById.a.attachments)).toEqual(["one", "two"]);
  });

  it("conversation.changed runtime reemplaza summary y delete usa updated_at mas reciente", () => {
    const deleteConversation = vi.fn(); installBridge({ deleteConversation });
    apply({ type: "conversation.changed", conversation_id: "a", conversation: { ...summary("a", "running"), updated_at: "v2" }, change: "runtime" });
    apply({ type: "conversation.changed", conversation_id: "a", conversation: { ...summary("a", "idle"), updated_at: "v3" }, change: "runtime" });
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    expect(useNexoStore.getState().deleteConversation("a", "borrar a")).toBe(true);
    expect(deleteConversation).toHaveBeenCalledWith("a", "borrar a", "v3");
  });

  it("cloud approval conserva batch/destino/retencion y reject usa job_id sin aprobar", () => {
    const approve = vi.fn(); const runTool = vi.fn(); const reject = vi.fn(); installBridge({ approve, runTool, reject });
    apply({ type: "approval", conversation_id: "a", turn_id: "cloud", kind: "cloud_fallback", confirm_strict: true, summary: "Enviar 2 adjuntos", job_id: "job-cloud", egress: { destination: "Proveedor X", retention: "sin persistencia", delivery: "upload", provider: "x", model: "m", attachments: [{ attachment_id: "one", display_name: "one.bin", size_bytes: 1, media_type: "application/octet-stream", destination: "Proveedor X", retention: "sin persistencia", delivery: "upload", sha256: "a".repeat(64) }, { attachment_id: "two", display_name: "two.bin", size_bytes: 2, media_type: "application/octet-stream", destination: "Proveedor X", retention: "sin persistencia", delivery: "upload", sha256: "b".repeat(64) }] } });
    expect(useNexoStore.getState().pendingApproval?.egress).toMatchObject({ destination: "Proveedor X", retention: "sin persistencia", attachments: [{ display_name: "one.bin" }, { display_name: "two.bin" }] });
    useNexoStore.getState().reject(); expect(reject).toHaveBeenCalledWith("a", "cloud", "job-cloud"); expect(approve).not.toHaveBeenCalled(); expect(runTool).not.toHaveBeenCalled();
  });

  it("cloud approval reconstruye el shape publico sin files, diff ni extras nested", () => {
    const destination = "https://api.anthropic.com/v1/messages";
    const item = { attachment_id: "one", display_name: "one.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "request", delivery: "files", sha256: "a".repeat(64), source_path: "C:\\private\\one.bin" };
    const unsafe = { type: "approval", conversation_id: "a", turn_id: "cloud", kind: "provider_egress", confirm_strict: true, summary: "Enviar", job_id: "job", files: ["C:\\private\\one.bin"], diff: "secret diff", private_path: "/home/private", egress: { destination, retention: "request", delivery: "files", provider: "Anthropic", model: "anthropic:claude/sonnet", manifests: [item], attachments: [item], source_path: "C:\\private" } } as unknown as BridgeEvent;
    apply(unsafe);
    const pending = useNexoStore.getState().pendingApproval;
    expect(pending).toEqual({ type: "approval", conversation_id: "a", turn_id: "cloud", kind: "provider_egress", confirm_strict: true, summary: "Enviar", job_id: "job", egress: { destination, retention: "request", delivery: "files", provider: "Anthropic", model: "anthropic:claude/sonnet", manifests: [{ attachment_id: "one", display_name: "one.bin", size_bytes: 1, media_type: "application/octet-stream", destination, retention: "request", delivery: "files", sha256: "a".repeat(64) }] } });
    expect(JSON.stringify(pending)).not.toMatch(/private|source_path|secret diff/u);
  });

  it("approve/reject usan turn_id y job_id server-owned por conversacion", () => {
    const approve = vi.fn(); const reject = vi.fn(); installBridge({ approve, reject });
    apply({ type: "approval", conversation_id: "a", turn_id: "ta-old", kind: "patch", confirm_strict: false, summary: "Vieja" });
    apply({ type: "approval", conversation_id: "a", turn_id: "ta", kind: "patch", confirm_strict: false, summary: "A" });
    apply({ type: "approval", conversation_id: "b", turn_id: "tb", kind: "action", confirm_strict: false, summary: "B", job_id: "job-b" });
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    useNexoStore.getState().approve("token-b");
    expect(approve).toHaveBeenCalledWith("b", "tb", "job-b", "token-b");
    apply({ type: "conversation.changed", conversation_id: "a", conversation: summary("a"), change: "active" });
    useNexoStore.getState().reject();
    expect(reject).toHaveBeenCalledWith("a", "ta", "");
  });

  it("decide una aprobacion por identidad completa sin depender de la conversacion visible", () => {
    const approve = vi.fn(); const reject = vi.fn(); installBridge({ approve, reject });
    apply({ type: "approval", conversation_id: "a", turn_id: "ta", kind: "action", confirm_strict: true, summary: "A", job_id: "job-a" });
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });

    expect(useNexoStore.getState().approveFor("a", "turn-obsoleto", "job-a", "TOKEN")).toBe(false);
    expect(approve).not.toHaveBeenCalled();
    expect(useNexoStore.getState().conversationsById.a.pendingApproval?.turn_id).toBe("ta");

    expect(useNexoStore.getState().approveFor("a", "ta", "job-a", "TOKEN")).toBe(true);
    expect(approve).toHaveBeenCalledWith("a", "ta", "job-a", "TOKEN");
    expect(useNexoStore.getState().conversationsById.a.pendingApproval?.turn_id).toBe("ta");
    expect(useNexoStore.getState().approveFor("a", "ta", "job-a", "TOKEN")).toBe(false);
    expect(approve).toHaveBeenCalledTimes(1);
    expect(useNexoStore.getState().activeConversationId).toBe("b");

    apply({ type: "error", conversation_id: "a", turn_id: "ta", message: "Fallo transitorio" });
    apply({ type: "approval", conversation_id: "a", turn_id: "ta-2", kind: "patch", confirm_strict: false, summary: "A2" });
    expect(useNexoStore.getState().rejectFor("a", "ta-2", "")).toBe(true);
    expect(reject).toHaveBeenCalledWith("a", "ta-2", "");
    expect(useNexoStore.getState().conversationsById.a.pendingApproval?.turn_id).toBe("ta-2");
    expect(useNexoStore.getState().rejectFor("a", "ta-2", "")).toBe(false);
    apply({ type: "error", conversation_id: "a", turn_id: "ta-2", message: "Reintenta" });
    expect(useNexoStore.getState().rejectFor("a", "ta-2", "")).toBe(true);
    expect(reject).toHaveBeenCalledTimes(2);
  });

  it("hidrata historial tardio sin perder la cola viva del turno recuperado", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "live" });
    apply({ type: "token", conversation_id: "a", turn_id: "live", draft_seq: 0, text: "en curso" });
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "anterior" }] });
    const conversation = useNexoStore.getState().conversationsById.a;
    expect(conversation.historyHydrated).toBe(true);
    expect(conversation.messages).toHaveLength(2);
    expect(conversation.messages[0]).toMatchObject({ kind: "user", text: "anterior" });
    expect(conversation.messages[1]).toMatchObject({ kind: "assistant", draftText: "en curso" });
  });

  it("rehidrata durante un turno vivo sin duplicar ni descartar su cola", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "live" });
    apply({ type: "token", conversation_id: "a", turn_id: "live", draft_seq: 0, text: "en curso" });
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "anterior" }] });
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "anterior actualizado" }] });

    const messages = useNexoStore.getState().conversationsById.a.messages;
    expect(messages).toHaveLength(2);
    expect(messages[0]).toMatchObject({ kind: "user", text: "anterior actualizado" });
    expect(messages[1]).toMatchObject({ kind: "assistant", turnId: "live", draftText: "en curso", streaming: true });
  });

  it("turn.end de decision fallida habilita reintento, pero exito consume el gate", () => {
    const approve = vi.fn(); installBridge({ approve });
    apply({ type: "approval", conversation_id: "a", turn_id: "ta", kind: "patch", confirm_strict: false, summary: "A" });
    expect(useNexoStore.getState().approveFor("a", "ta", "", "")).toBe(true);
    apply({ type: "error", conversation_id: "a", turn_id: "otro", message: "Error ajeno" });
    expect(useNexoStore.getState().approveFor("a", "ta", "", "")).toBe(false);
    apply({ type: "turn.end", conversation_id: "a", turn_id: "ta", status: "error" });
    expect(useNexoStore.getState().conversationsById.a.pendingApproval?.turn_id).toBe("ta");
    expect(useNexoStore.getState().approveFor("a", "ta", "", "")).toBe(true);
    apply({ type: "turn.end", conversation_id: "a", turn_id: "ta", status: "ok" });
    expect(useNexoStore.getState().conversationsById.a.pendingApproval).toBeNull();
    expect(useNexoStore.getState().approveFor("a", "ta", "", "")).toBe(false);
    expect(approve).toHaveBeenCalledTimes(2);
  });

  it("rechazo stale de approval no inventa runtime failed ni pierde el gate", () => {
    apply({ type: "approval", conversation_id: "a", turn_id: "ta", kind: "patch", confirm_strict: false, summary: "A" });
    apply({ type: "error", conversation_id: "a", turn_id: "stale", message: "Aprobacion rechazada: turn_id obsoleto" });
    const a = useNexoStore.getState().conversationsById.a;
    expect(a.summary.runtime_status).toBe("awaiting_approval"); expect(a.pendingApproval?.turn_id).toBe("ta");
    expect(a.messages.at(-1)).toMatchObject({ kind: "error", turnId: "stale" });
  });

  it("revelar una ruta libre no invoca APIs de abrir o revelar", async () => {
    const openAttachment = vi.fn(); const revealAttachment = vi.fn(); installBridge({ openAttachment, revealAttachment });
    await useNexoStore.getState().revealPath("C:\\secreto.txt");
    expect(openAttachment).not.toHaveBeenCalled();
    expect(revealAttachment).not.toHaveBeenCalled();
    expect(useNexoStore.getState().toasts.at(-1)).toMatchObject({ kind: "warn", text: expect.stringContaining("deshabilitado") });
  });

  it("tombstone ignora eventos tardios ordinarios y solo autoridad recrea", () => {
    apply({ type: "conversation.deleted", conversation_id: "a", deleted_conversation_id: "a" });
    apply({ type: "token", conversation_id: "a", turn_id: "late", draft_seq: 0, text: "fantasma" });
    apply({ type: "runtime.status", conversation_id: "a", status: "running" });
    apply({ type: "attachment.staged", id: "late", operation_id: "late", conversation_id: "a", attachments: [attachment("a", "ghost")] });
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "assistant", content: "fantasma" }] });
    expect(useNexoStore.getState().conversationsById.a).toBeUndefined();
    expect(useNexoStore.getState().activeConversationId).toBeNull();
    expect(useNexoStore.getState().messages).toEqual([]);
    apply({ type: "conversation.changed", conversation_id: "a", conversation: summary("a"), change: "restore" });
    expect(useNexoStore.getState().conversationsById.a.summary.conversation_id).toBe("a");
  });

  it("catalogos model/commands de B inactiva no cambian controles de A", () => {
    const modelA = { target_id: "a-model", provider: "ollama", model: "a", display_name: "A", origin: "configured" as const, scope: "local" as const, ready: true, capabilities: [] };
    const modelB = { target_id: "b-model", provider: "remote", model: "b", display_name: "B", origin: "discovered" as const, scope: "cloud" as const, ready: false, blocker: "sin credencial", capabilities: ["vision"] };
    const commandA = { name: "a", description: "A", usage: "/a", arguments: [], keywords: [], available: true };
    const commandB = { name: "b", description: "B", usage: "/b", arguments: ["id"], keywords: ["b"], available: false };
    apply({ type: "model.catalog", conversation_id: "a", models: [modelA] }); apply({ type: "commands.catalog", conversation_id: "a", commands: [commandA] });
    apply({ type: "model.catalog", conversation_id: "b", models: [modelB] }); apply({ type: "commands.catalog", conversation_id: "b", commands: [commandB] });
    expect(useNexoStore.getState().models).toEqual([modelA]); expect(useNexoStore.getState().commands).toEqual([commandA]);
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    expect(useNexoStore.getState().models).toEqual([modelB]); expect(useNexoStore.getState().commands).toEqual([commandB]);
    apply({ type: "model.catalog", conversation_id: "a", models: [] });
    expect(useNexoStore.getState().models).toEqual([modelB]);
  });

  it("error/cancel staging termina solo la operacion y eventos tardios son inocuos", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "chat-a" });
    apply({ type: "conversation.changed", conversation_id: "b", conversation: summary("b"), change: "active" });
    apply({ type: "attachment.progress", id: "desktop-stage-op", operation_id: "desktop-stage-op", conversation_id: "a", progress: { item_index: 0, item_count: 1, completed_bytes: 1, total_bytes: 10, status: "copying" } });
    apply({ type: "error", conversation_id: "a", operation_id: "desktop-stage-op", code: "cancelled", message: "cancelado; temporal limpiado" });
    const terminal = useNexoStore.getState().conversationsById.a.attachmentOperations["desktop-stage-op"];
    expect(terminal).toMatchObject({ status: "cancelled", finished: true, errorCode: "cancelled" });
    expect(useNexoStore.getState().conversationsById.a.summary.runtime_status).toBe("running");
    expect(useNexoStore.getState().conversationsById.a.messages.filter((message) => message.kind === "error")).toHaveLength(0);
    apply({ type: "attachment.staged", id: "desktop-stage-op", operation_id: "desktop-stage-op", conversation_id: "a", attachments: [attachment("a", "late")] });
    apply({ type: "attachment.progress", id: "desktop-stage-op", operation_id: "desktop-stage-op", conversation_id: "a", progress: { item_index: 0, item_count: 1, completed_bytes: 10, total_bytes: 10, status: "completed" } });
    expect(useNexoStore.getState().conversationsById.a.attachments.late).toBeUndefined();
    expect(useNexoStore.getState().conversationsById.a.attachmentOperations["desktop-stage-op"]).toBe(terminal);
    expect(useNexoStore.getState().activeConversationId).toBe("b");
  });

  it("resultado async tras delete no revive slice ni devuelve IDs", async () => {
    let resolve!: (refs: AttachmentRef[]) => void;
    installBridge({ stagePickedFiles: () => new Promise((done) => { resolve = done; }) });
    const pending = useNexoStore.getState().attachFiles();
    apply({ type: "conversation.deleted", conversation_id: "a", deleted_conversation_id: "a" });
    resolve([attachment("a", "late")]);
    expect(await pending).toEqual([]); expect(useNexoStore.getState().conversationsById.a).toBeUndefined();
  });

  it("permission.warning se registra y permission.change applied limpia warning y decision", () => {
    apply({ type: "permission.warning", conversation_id: "a", mode: "automatic", warning: "Advertencia de auto" });
    expect(useNexoStore.getState().permissionWarning).toEqual({ mode: "automatic", warning: "Advertencia de auto" });

    // Cuando llega applied, se debe limpiar la advertencia y actualizar el modo
    apply({ type: "permission.change", conversation_id: "a", mode: "automatic", status: "applied" });
    expect(useNexoStore.getState().permissionWarning).toBeNull();
    expect(useNexoStore.getState().permissionMode).toBe("automatic");
    expect(useNexoStore.getState().permissionDecisionMode).toBeNull();
  });

  it("permission.change pending_next_turn limpia permissionDecisionMode", () => {
    apply({ type: "permission.change", conversation_id: "a", mode: "ask", status: "requires_decision", choices: ["interrupt_now", "next_turn"] });
    expect(useNexoStore.getState().permissionDecisionMode).toBe("ask");

    apply({ type: "permission.change", conversation_id: "a", mode: "ask", status: "pending_next_turn" });
    expect(useNexoStore.getState().permissionDecisionMode).toBeNull();
  });

  it("error de credenciales fija credentialError y catalog lo limpia", () => {
    apply({ type: "error", id: "desktop-credential-1234", conversation_id: "a", message: "Key invalida" });
    expect(useNexoStore.getState().credentialError).toBe("Key invalida");

    apply({ type: "credentials.catalog", conversation_id: "a", credentials: [] });
    expect(useNexoStore.getState().credentialError).toBeNull();
  });

  it("isAuthorizedPath y openFile soportan backslashes de Windows", () => {
    const setFile = vi.fn();
    installBridge({ runTool: setFile });

    // Simula tool.result search_files con ruta Windows
    apply({
      type: "tool.result",
      id: "search-1",
      conversation_id: "a",
      name: "search_files",
      result: {
        output: "ok",
        artifacts: { results: [{ path: "src\\renderer\\App.tsx" }] },
      },
    });

    // Debe autorizar tanto la version con backslash como con forward slash
    useNexoStore.getState().openFile("src/renderer/App.tsx");
    expect(setFile).toHaveBeenCalledWith("a", "read_file", { path: "src/renderer/App.tsx", max_chars: 200_000 }, undefined, undefined, undefined, expect.stringMatching(/^desktop-file-read-/));
  });

  it("setEffort y setModel dejan la seleccion pendiente: solo effort.changed/model.changed la aplican (A9)", () => {
    const setEffort = vi.fn();
    const setModel = vi.fn();
    installBridge({ setEffort, setModel });

    useNexoStore.getState().setEffort("a", "high");
    expect(useNexoStore.getState().conversationsById["a"]?.pendingEffort).toBe("high");
    expect(useNexoStore.getState().conversationsById["a"]?.summary.reasoning_effort).toBe("medium");
    expect(setEffort).toHaveBeenCalledWith("a", "high");

    useNexoStore.getState().setModel("a", "custom-model");
    expect(useNexoStore.getState().conversationsById["a"]?.pendingModelId).toBe("custom-model");
    expect(useNexoStore.getState().conversationsById["a"]?.summary.model_target_id).toBe("auto");
    expect(setModel).toHaveBeenCalledWith("a", "custom-model");
  });
});

describe("historial de fases por turno", () => {
  beforeEach(() => { reset(); vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T10:00:00Z")); });
  afterEach(() => { vi.useRealTimers(); });
  const assistant = (turnId: string) => useNexoStore.getState().conversationsById.a.messages.find((m) => m.kind === "assistant" && m.turnId === turnId) as AssistantMessage;

  it("turn.start crea el turno con fases vacias e inicio medido en el cliente", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    expect(assistant("t1")).toMatchObject({ phases: [], phase: null, startedAt: Date.now(), endedAt: null });
  });

  it("anade una entrada por evento phase con su instante y conserva la fase actual", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "interpret", message: "Interpretando tarea…", iteration: 1 });
    vi.advanceTimersByTime(1500);
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "gather", message: "Leyendo archivos…", iteration: 1 });
    vi.advanceTimersByTime(2500);
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "model", message: "Generando respuesta con X…", iteration: 2 });
    const m = assistant("t1");
    expect(m.phases.map((p) => [p.stage, p.iteration, p.at - m.startedAt])).toEqual([["interpret", 1, 0], ["gather", 1, 1500], ["model", 2, 4000]]);
    expect(m.phases[2].message).toBe("Generando respuesta con X…");
    expect(m.phase).toEqual({ stage: "model", message: "Generando respuesta con X…", iteration: 2 });
  });

  it("turn.end cierra el turno con endedAt, limpia la fase actual y conserva el historial", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "model", message: "m", iteration: 1 });
    vi.advanceTimersByTime(3000);
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    const m = assistant("t1");
    expect(m.phase).toBeNull();
    expect(m.phases).toHaveLength(1);
    expect(m.endedAt! - m.startedAt).toBe(3000);
  });

  it("un turno nuevo reinicia las fases y no hereda las del anterior", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "model", message: "m", iteration: 1 });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    vi.advanceTimersByTime(10_000);
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t2" });
    expect(assistant("t2")).toMatchObject({ phases: [], startedAt: Date.now(), endedAt: null });
    expect(assistant("t1").phases).toHaveLength(1);
  });

  it("un turn.start repetido no pierde fases ni inicio", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "gather", message: "g", iteration: 1 });
    const startedAt = assistant("t1").startedAt;
    vi.advanceTimersByTime(500);
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    expect(assistant("t1")).toMatchObject({ startedAt });
    expect(assistant("t1").phases).toHaveLength(1);
  });

  it("phase de un turno que ya termino no se anade y el historial restaurado trae fases vacias", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "model", message: "tarde", iteration: 1 });
    expect(assistant("t1").phases).toEqual([]);
    apply({ type: "conversation.history", conversation_id: "b", messages: [{ role: "user", content: "hola" }, { role: "assistant", content: "buenas" }] });
    const restored = useNexoStore.getState().conversationsById.b.messages[1] as AssistantMessage;
    expect(restored).toMatchObject({ phases: [], endedAt: null });
  });

  it("una desconexion del sidecar cierra el turno en curso con endedAt", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    vi.advanceTimersByTime(700);
    useNexoStore.getState().setSidecarState("down", "x");
    const m = assistant("t1");
    expect(m).toMatchObject({ streaming: false, status: "cancelled" });
    expect(m.endedAt! - m.startedAt).toBe(700);
  });

  it("el historial de fases tiene tope y conserva las mas recientes", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    for (let i = 0; i < 250; i++) apply({ type: "phase", conversation_id: "a", turn_id: "t1", stage: "revise", message: `r${i}`, iteration: i });
    const m = assistant("t1");
    expect(m.phases).toHaveLength(200);
    expect(m.phases[0].message).toBe("r50");
    expect(m.phases[199].message).toBe("r249");
  });
});

it("P8: hilos secundarios creados y activos en fondo no roban foco ni contaminan el chat activo", () => {
  reset();
  apply({ type: "conversation.changed", conversation_id: "bg-thread", conversation: summary("bg-thread"), change: "created" });
  expect(useNexoStore.getState().activeConversationId).toBe("a");

  apply({ type: "turn.start", conversation_id: "bg-thread", turn_id: "t-bg" });
  apply({ type: "token", conversation_id: "bg-thread", turn_id: "t-bg", draft_seq: 0, text: "BORRADOR_FONDO" });
  apply({ type: "message", conversation_id: "bg-thread", turn_id: "t-bg", text: "RESPUESTA_FONDO" });
  apply({ type: "turn.end", conversation_id: "bg-thread", turn_id: "t-bg", status: "ok" });

  const state = useNexoStore.getState();
  expect(state.activeConversationId).toBe("a");
  expect(state.messages).toHaveLength(0);
  expect(state.conversationsById["a"].messages).toHaveLength(0);
  expect(state.conversationsById["bg-thread"].messages).toHaveLength(1);
});
