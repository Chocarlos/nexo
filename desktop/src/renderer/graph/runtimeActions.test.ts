import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { composerScope, useComposerBus } from "../components/composerBus";
import { useNexoStore } from "../store";
import { selectPanelShown, useUiStore } from "../uiStore";
import { currentGraphScope, insertGraphContext, openGraphFile, runGraphTests } from "./runtimeActions";

const listeners = new Set<(event: BridgeEvent) => void>();
const run = vi.fn<NexoBridgeApi["runTool"]>();
const controller = () => new AbortController().signal;
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: id,
  primary_working_directory: `C:/${id}`, permission_mode: "ask", reasoning_effort: "none", model_target_id: "auto",
  runtime_status: "idle", queued_position: null, created_at: "", updated_at: "", archived_at: null,
});
function reply(result: Record<string, unknown>, call = run.mock.lastCall!) {
  for (const listener of listeners) listener({ type: "tool.result", id: call[6], conversation_id: call[0], name: call[1], result });
}
const content = (text = "actual source") => ({ status: "ok", output: text, artifacts: { path: "a.py", extractor: "text" } });
beforeEach(() => {
  listeners.clear(); run.mockReset();
  run.mockImplementation((_id, _name, _args, _approved, _approvalId, _token, requestId) => requestId!);
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { runTool: run,
    onEvent: (listener) => { listeners.add(listener); return () => listeners.delete(listener); }, onSidecarState: () => () => {},
  };
  useNexoStore.setState({ sidecarState: "ready", capabilities: { features: { code_graph: 1 } }, conversationsById: {}, conversationTombstones: {} });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a"), summary("b")], active_conversation_id: "a" });
  useUiStore.setState({ route: "graph", panelOpen: false });
  useComposerBus.setState({ request: null, drafts: {} });
});
afterEach(() => { delete (window as unknown as { nexo?: unknown }).nexo; });

describe("acciones productivas del grafo", () => {
  it("abre solo el contenido recibido del runtime y registra el archivo de esa conversacion", async () => {
    const pending = openGraphFile("a", currentGraphScope()!, "a.py", controller());
    expect(useNexoStore.getState().activeFile).toBeNull();
    expect(run.mock.lastCall?.[1]).toBe("read_file");
    expect(run.mock.lastCall?.[2]).toMatchObject({ workspace_only: true });
    reply(content()); await pending;
    expect(useNexoStore.getState().activeFile).toMatchObject({ path: "a.py", content: "actual source", editable: true });
    expect(useNexoStore.getState().conversationsById.b.activeFile).toBeNull();
    expect(useUiStore.getState()).toMatchObject({ route: "conversation", panelTab: "files" });
    expect(selectPanelShown(useUiStore.getState())).toBe(true);
  });
  it("no presenta un extracto recortado como archivo editable ni pisa cambios sin guardar", async () => {
    const pending = openGraphFile("a", currentGraphScope()!, "a.py", controller());
    reply({ ...content(), artifacts: { ...content().artifacts, degraded: true } }); await pending;
    expect(useNexoStore.getState().activeFile?.editable).toBe(false);
    const dirty = { ...useNexoStore.getState().activeFile!, content: "unsaved" };
    useNexoStore.setState((state) => ({ activeFile: dirty, conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, activeFile: dirty } } }));
    const next = openGraphFile("a", currentGraphScope()!, "a.py", controller());
    reply(content("replacement")); await expect(next).rejects.toThrow("unsaved-file");
    expect(useNexoStore.getState().activeFile?.content).toBe("unsaved");
  });
  it.each(["saving", "saveApproval"] as const)("conserva el guardado pendiente del visor: %s", async (kind) => {
    const file = { path: "old.py", content: "same", originalContent: "same", saving: kind === "saving", editable: true, extractor: "text",
      ...(kind === "saveApproval" ? { saveApproval: { approvalId: "grant", turnId: "save-turn" } } : {}) };
    useNexoStore.setState((state) => ({ activeFile: file, conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, activeFile: file } } }));
    const pending = openGraphFile("a", currentGraphScope()!, "a.py", controller());
    reply(content()); await expect(pending).rejects.toThrow("unsaved-file");
    expect(useNexoStore.getState().conversationsById.a.activeFile).toBe(file);
  });
  it("una lectura anterior del visor no sustituye la apertura confirmada del grafo", async () => {
    useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a,
      fileOpen: { path: "old.py", requestId: "desktop-file-read-old" }, authorizedPaths: ["old.py"] } } }));
    const pending = openGraphFile("a", currentGraphScope()!, "a.py", controller());
    reply(content()); await pending;
    useNexoStore.getState().applyEvent({ type: "tool.result", conversation_id: "a", id: "desktop-file-read-old", name: "read_file",
      result: { status: "ok", output: "old file", artifacts: { path: "old.py", extractor: "text" } } });
    expect(useNexoStore.getState().conversationsById.a.activeFile?.path).toBe("a.py");
  });
  it("inserta una lectura real en el borrador propio y nunca llama chat", async () => {
    const scope = currentGraphScope()!;
    const pending = insertGraphContext("a", scope, "a.py", controller(), (path) => `Context: ${path}`);
    expect(useComposerBus.getState().request).toBeNull();
    reply(content("````\ncode")); await pending;
    expect(useComposerBus.getState().request).toMatchObject({ scope, text: "Context: a.py\n`````\n````\ncode\n`````" });
    expect(run).toHaveBeenCalledTimes(1);
    expect(run.mock.lastCall?.[1]).toBe("read_file");
  });
  it("respeta el presupuesto del contexto aunque un resultado exceda lo solicitado", async () => {
    const pending = insertGraphContext("a", currentGraphScope()!, "a.py", controller(), () => "context");
    reply(content("x".repeat(20_000))); await pending;
    const draft = useComposerBus.getState().request!.text;
    expect(draft.split("\n")[2]?.length).toBe(16_000);
  });
  it("descarta una lectura vieja antes de abrir o insertar en otro proyecto", async () => {
    const pending = insertGraphContext("a", currentGraphScope()!, "a.py", controller(), () => "context");
    useNexoStore.setState({ activeConversationId: "b" });
    reply(content("private A")); await expect(pending).rejects.toThrow("cancelled");
    expect(useComposerBus.getState().request).toBeNull();
    expect(useUiStore.getState().route).toBe("graph");
  });
  it("no usa el scope de A para solicitar una accion en B", async () => {
    await expect(openGraphFile("b", currentGraphScope()!, "a.py", controller())).rejects.toThrow("cancelled");
    expect(run).not.toHaveBeenCalled();
  });
  it.each(["../outside.py", "C:/outside.py", "/outside.py"])("rechaza ruta ajena antes de pedir lectura: %s", async (path) => {
    await expect(openGraphFile("a", currentGraphScope()!, path, controller())).rejects.toThrow("invalid-path");
    expect(run).not.toHaveBeenCalled();
  });
  it("una aprobacion pendiente de tests no se anuncia como pass ni se autoaprueba", async () => {
    const pending = runGraphTests("a", currentGraphScope()!, ["tests/test_a.py"], controller());
    expect(run.mock.lastCall?.[2]).toEqual({ paths: ["tests/test_a.py"] });
    expect(run.mock.lastCall?.[3]).toBeUndefined();
    reply({ status: "blocked", requires_approval: true });
    expect(await pending).toBe("awaiting-approval");
    expect(run).toHaveBeenCalledTimes(1);
  });
  it.each([["ok", 0, "completed"], ["failed", 1, "failed"], ["ok", undefined, "unverified"], ["blocked", undefined, "blocked"], ["cancelled", undefined, "cancelled"]])("tests %s/%s refleja evidencia real", async (status, returncode, expected) => {
    const pending = runGraphTests("a", currentGraphScope()!, ["tests/test_a.py"], controller());
    reply({ status, artifacts: { returncode } }); expect(await pending).toBe(expected);
  });
  it("borrar la conversacion elimina borradores y peticiones de sus proyectos", () => {
    const own = composerScope("a", "C:/a", "a"), other = composerScope("b", "C:/b", "b");
    useComposerBus.getState().setDraft(own, "private A"); useComposerBus.getState().setDraft(other, "B");
    useComposerBus.getState().insert("private A", own);
    useNexoStore.getState().applyEvent({ type: "conversation.deleted", conversation_id: "b", deleted_conversation_id: "a" });
    expect(useComposerBus.getState().drafts).toEqual({ [other]: "B" });
    expect(useComposerBus.getState().request).toBeNull();
  });
});
