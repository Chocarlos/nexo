import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import type { NexoBridgeApi } from "./bridge";
import { useNexoStore } from "./store";

function bridgeMock(): NexoBridgeApi {
  const noop = () => undefined;
  return {
    sendChat: noop, approve: noop, reject: noop, cancel: noop, requestStatus: noop,
    listConversations: noop, createConversation: noop, activateConversation: noop, requestConversation: noop,
    renameConversation: noop, archiveConversation: noop, restoreConversation: noop, deleteConversation: noop,
    listModels: noop, setModel: noop, setEffort: noop, listCommands: noop, listCredentials: noop, setCredential: noop, deleteCredential: noop, setParallelism: noop,
    removeAttachment: noop, cancelAttachment: noop, setPermission: noop, addWorkingDirectory: noop,
    getAttachmentThumbnail: async () => ({ mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" }),
    openAttachment: noop, revealAttachment: noop, requestAttachmentExtraction: noop,
    openAsProject: noop, runTool: () => "desktop-tool-test", cancelSearch: noop,
    onEvent: () => noop, onSidecarState: (handler) => { handler("ready"); return noop; },
    stagePickedFiles: async () => [], stageDroppedFiles: async () => [], stageClipboardImage: async () => [],
    pickWorkspace: async () => null, getWorkspace: async () => null, pickDirectory: async () => null,
  };
}

describe("App multi-conversacion", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => undefined;
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, messages: [], toasts: [], logs: [] });
    (window as unknown as { nexo: NexoBridgeApi }).nexo = bridgeMock();
  });
  afterEach(() => { cleanup(); delete (window as unknown as { nexo?: NexoBridgeApi }).nexo; });

  it("renderiza landmarks accesibles del armazon v1", () => {
    render(<App />);
    expect(screen.getByRole("navigation", { name: "Secciones" })).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "Conversaciones" })).toBeTruthy();
    expect(screen.getByRole("banner")).toBeTruthy();
    expect(screen.getByText("Saltar al contenido").getAttribute("href")).toBe("#content");
  });

  it("limpia exactamente los listeners al desmontar", () => {
    const offEvent = vi.fn(); const offState = vi.fn();
    const mock = bridgeMock(); mock.onEvent = () => offEvent; mock.onSidecarState = () => offState;
    (window as unknown as { nexo: NexoBridgeApi }).nexo = mock;
    const view = render(<App />); view.unmount();
    expect(offEvent).toHaveBeenCalledTimes(1); expect(offState).toHaveBeenCalledTimes(1);
  });

  it("hidrata el catalogo al quedar ready y solicita el slice completo de la activa", async () => {
    const listConversations = vi.fn(); const requestConversation = vi.fn(); const requestStatus = vi.fn();
    const listModels = vi.fn(); const listCommands = vi.fn(); const listCredentials = vi.fn();
    let emit: Parameters<NexoBridgeApi["onEvent"]>[0] | undefined;
    const mock = bridgeMock();
    Object.assign(mock, { listConversations, requestConversation, requestStatus, listModels, listCommands, listCredentials });
    mock.onEvent = (handler) => { emit = handler; return () => undefined; };
    (window as unknown as { nexo: NexoBridgeApi }).nexo = mock;

    render(<App />);
    expect(listConversations).toHaveBeenCalledWith(true);
    act(() => {
      emit?.({
        type: "conversation.catalog", active_conversation_id: "conversation-a", conversations: [{
          conversation_id: "conversation-a", title: "A", project_id: null, primary_working_directory: null,
          permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
          queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
        }],
      });
    });

    await waitFor(() => expect(requestConversation).toHaveBeenCalledWith("conversation-a"));
    expect(requestStatus).toHaveBeenCalledWith("conversation-a");
    expect(listModels).toHaveBeenCalledWith("conversation-a");
    expect(listCommands).toHaveBeenCalledWith("conversation-a");
    expect(listCredentials).toHaveBeenCalledWith("conversation-a");
    expect(useNexoStore.getState().activeConversationId).toBe("conversation-a");
  });

  it.each([[{ missions_view: 1 }, 1], [{}, 0]])("pide la ultima mision de la activa solo si el motor la publica (%o)", async (features, calls) => {
    const requestMission = vi.fn(); const requestConversation = vi.fn();
    let emit: Parameters<NexoBridgeApi["onEvent"]>[0] | undefined;
    const mock = bridgeMock();
    Object.assign(mock, { requestMission, requestConversation });
    mock.onEvent = (handler) => { emit = handler; return () => undefined; };
    (window as unknown as { nexo: NexoBridgeApi }).nexo = mock;
    useNexoStore.setState({ capabilities: { features } as never });
    render(<App />);
    act(() => {
      emit?.({ type: "conversation.catalog", active_conversation_id: "conversation-a", conversations: [{
        conversation_id: "conversation-a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
        model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null }] });
    });
    await waitFor(() => expect(requestConversation).toHaveBeenCalledWith("conversation-a"));
    expect(requestMission).toHaveBeenCalledTimes(calls);
    if (calls) expect(requestMission).toHaveBeenCalledWith("conversation-a");
  });
});
