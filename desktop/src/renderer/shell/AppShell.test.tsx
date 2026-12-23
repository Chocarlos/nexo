import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, PENDING_PROMPT_TTL_MS, useUiStore } from "../uiStore";
import { useGlobalShortcuts, usePendingPrompt } from "./AppShell";

const summary = (conversation_id: string): ConversationSummary => ({
  conversation_id, title: conversation_id, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function catalog(ids: string[], active: string | null) {
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: ids.map(summary), active_conversation_id: active });
}

function Pending() { usePendingPrompt(); return null; }
function Shortcuts({ modal = false }: { modal?: boolean }) { useGlobalShortcuts(); return modal ? <div role="dialog" aria-modal="true"><input aria-label="campo modal" /></div> : null; }

describe("primer mensaje desde Inicio", () => {
  const sendChat = vi.fn();
  beforeEach(() => {
    sendChat.mockReset();
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, sendChat });
    useUiStore.setState({ pendingPrompt: null, route: "home", history: ["home"], historyIndex: 0, prefs: { ...DEFAULT_PREFS } });
  });
  afterEach(() => { cleanup(); vi.useRealTimers(); });

  it("no lo envia a una conversacion existente que se activa mientras se crea la nueva", () => {
    catalog(["a", "b"], "a");
    useUiStore.getState().setPendingPrompt("arregla el test", ["a", "b"]);
    render(<Pending />);
    // El usuario abre B (existente; su historial aun no ha llegado => messages vacio).
    act(() => useNexoStore.getState().activateConversation("b"));
    expect(sendChat).not.toHaveBeenCalled();
    // Llega la conversacion nueva C desde el runtime.
    act(() => catalog(["a", "b", "c"], "c"));
    expect(sendChat).toHaveBeenCalledTimes(1);
    expect(sendChat).toHaveBeenCalledWith("arregla el test");
    expect(useUiStore.getState().pendingPrompt).toBeNull();
    act(() => catalog(["a", "b", "c"], "c"));
    expect(sendChat).toHaveBeenCalledTimes(1);
  });

  it("no lo envia a la conversacion activa que restaura el catalogo al arrancar", () => {
    useUiStore.getState().setPendingPrompt("hola", ["x"]);
    render(<Pending />);
    act(() => catalog(["x"], "x"));
    expect(sendChat).not.toHaveBeenCalled();
  });

  it("caduca si la creacion nunca llega y no se envia despues a otra conversacion nueva", () => {
    vi.useFakeTimers();
    catalog(["a"], "a");
    useUiStore.getState().setPendingPrompt("hola", ["a"]);
    render(<Pending />);
    act(() => { vi.advanceTimersByTime(PENDING_PROMPT_TTL_MS + 10); });
    expect(useUiStore.getState().pendingPrompt).toBeNull();
    act(() => catalog(["a", "z"], "z"));
    expect(sendChat).not.toHaveBeenCalled();
  });
});

describe("atajos globales", () => {
  const createConversation = vi.fn();
  beforeEach(() => {
    createConversation.mockReset();
    useNexoStore.setState({ activeConversationId: "a", conversationOrder: [], conversationsById: {}, createConversation });
    useUiStore.setState({ route: "conversation", history: ["conversation"], historyIndex: 0, viewport: 1440, sidebarOverlayOpen: false, panelOverlayOpen: false, sidebarVisible: true, panelOpen: false, panelTab: "changes" });
  });
  afterEach(cleanup);

  it("Ctrl N crea una sola conversacion aunque la tecla se repita", () => {
    render(<Shortcuts />);
    fireEvent.keyDown(window, { key: "n", ctrlKey: true });
    fireEvent.keyDown(window, { key: "n", ctrlKey: true, repeat: true });
    expect(createConversation).toHaveBeenCalledTimes(1);
  });

  it("no actua durante una composicion IME ni dentro de un dialogo modal", () => {
    const view = render(<Shortcuts modal />);
    fireEvent.keyDown(window, { key: "b", ctrlKey: true, isComposing: true });
    expect(useUiStore.getState().sidebarVisible).toBe(true);
    fireEvent.keyDown(view.getByLabelText("campo modal"), { key: "n", ctrlKey: true });
    expect(createConversation).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: "b", ctrlKey: true });
    expect(useUiStore.getState().sidebarVisible).toBe(true);
  });

  it("un modal abierto bloquea tambien eventos en window y en elementos externos", () => {
    useUiStore.setState({ paletteOpen: false });
    const view = render(<><Shortcuts modal /><input aria-label="externo" /></>);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    fireEvent.keyDown(view.getByLabelText("externo"), { key: "n", ctrlKey: true });
    expect(useUiStore.getState().paletteOpen).toBe(false);
    expect(createConversation).not.toHaveBeenCalled();
  });

  it("respeta el foco dentro de una aprobacion en linea sin bloquear el compositor", () => {
    useUiStore.setState({ paletteOpen: false });
    const view = render(<><Shortcuts /><section className="cv-appr"><input aria-label="token" /></section><textarea aria-label="borrador" /></>);
    const token = view.getByLabelText("token");
    token.focus();
    fireEvent.keyDown(token, { key: "k", ctrlKey: true });
    fireEvent.keyDown(window, { key: "n", ctrlKey: true });
    expect(useUiStore.getState().paletteOpen).toBe(false);
    expect(createConversation).not.toHaveBeenCalled();
    const draft = view.getByLabelText("borrador");
    draft.focus();
    fireEvent.keyDown(draft, { key: "k", ctrlKey: true });
    expect(useUiStore.getState().paletteOpen).toBe(true);
  });

  it("los atajos del panel que anuncian los tooltips funcionan en la conversacion", () => {
    render(<Shortcuts />);
    fireEvent.keyDown(window, { key: "D", ctrlKey: true, shiftKey: true });
    expect(useUiStore.getState()).toMatchObject({ panelOpen: true, panelTab: "changes" });
    fireEvent.keyDown(window, { key: "L", ctrlKey: true, shiftKey: true });
    expect(useUiStore.getState().panelTab).toBe("layers");
    fireEvent.keyDown(window, { key: "`", code: "Backquote", ctrlKey: true });
    expect(useUiStore.getState().panelTab).toBe("terminal");
    fireEvent.keyDown(window, { key: "p", ctrlKey: true });
    expect(useUiStore.getState().panelTab).toBe("files");
  });
});
