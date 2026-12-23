import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ConversationSummary, LibraryView } from "../../shared/protocol";
import { isOutgoingMcpView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { dispatchMcpCommand, OutgoingMcp } from "./OutgoingMcp";

const sendChat = vi.fn();
const digest = "a".repeat(64);
const view = (connected = false): NonNullable<LibraryView["mcp"]["outgoing"]> => ({
  config_path: "/repo/.mcp.json", error: null,
  servers: [{ name: "fixture", disabled: false, connected, command: '["python","server.py"]', config_digest: digest,
    tools: connected ? ["mcp_fixture_echo_message"] : [], tool_count: connected ? 1 : 0 }],
});

beforeEach(() => {
  setLanguage("es"); sendChat.mockReset();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, capabilities: null });
  const conversation: ConversationSummary = {
    conversation_id: "a", title: "A", project_id: null, primary_working_directory: "/repo", permission_mode: "ask",
    reasoning_effort: "medium", model_target_id: "qwen-local", runtime_status: "idle", queued_position: null,
    created_at: "u1", updated_at: "u1", archived_at: null,
  };
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [conversation] });
  useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, historyHydrated: true } } }));
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { sendChat, onEvent: () => () => {} };
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

it("lee sin iniciar y exige confirmación escrita antes de conectar el hash revisado", async () => {
  render(<OutgoingMcp view={view()} conversationId="a" onChanged={() => {}} />);
  expect(sendChat).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Conectar fixture" }));
  const dialog = await screen.findByRole("alertdialog", { name: "Confirmar conexión MCP" });
  expect(sendChat).not.toHaveBeenCalled();
  const confirm = within(dialog).getByRole("button", { name: "Conectar fixture" });
  expect(confirm.hasAttribute("disabled")).toBe(true);
  fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "conectar fixture" } });
  fireEvent.click(confirm);
  expect(sendChat).toHaveBeenCalledWith("a", `/mcp connect fixture ${digest}`, []);
});

it("solicita argumentos JSON, rechaza arrays y desconecta sin dar autoridad a la herramienta", () => {
  render(<OutgoingMcp view={view(true)} conversationId="a" onChanged={() => {}} />);
  const input = screen.getByRole("textbox", { name: "Argumentos JSON" });
  fireEvent.change(input, { target: { value: "[]" } });
  fireEvent.click(screen.getByRole("button", { name: "Solicitar llamada" }));
  expect(screen.getByRole("alert").textContent).toContain("objeto JSON");
  expect(sendChat).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: '{"text":"hola"}' } });
  fireEvent.click(screen.getByRole("button", { name: "Solicitar llamada" }));
  expect(sendChat).toHaveBeenCalledWith("a", '/mcp call mcp_fixture_echo_message {"text":"hola"}', []);
});

it("un cambio de conversación o motor ocupado no puede enviar al nuevo propietario", () => {
  useNexoStore.setState({ activeConversationId: "b" });
  expect(dispatchMcpCommand("a", "/mcp disconnect fixture")).toBe(false);
  expect(sendChat).not.toHaveBeenCalled();
  useNexoStore.setState({ activeConversationId: "a" });
  useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, sendPending: true } } }));
  expect(dispatchMcpCommand("a", "/mcp disconnect fixture")).toBe(false);
  expect(sendChat).not.toHaveBeenCalled();
});

it("valida nombres de servidor, hash y tokens de herramienta antes del renderer", () => {
  expect(isOutgoingMcpView(view())).toBe(true);
  const candidate = view(true);
  candidate.servers[0].tools = ["mcp_bad\n/mcp connect other"];
  expect(isOutgoingMcpView(candidate)).toBe(false);
  candidate.servers[0].tools = [];
  candidate.servers[0].name = "fixture other";
  expect(isOutgoingMcpView(candidate)).toBe(false);
  candidate.servers[0].name = "fixture";
  candidate.servers[0].config_digest = "changed";
  expect(isOutgoingMcpView(candidate)).toBe(false);
});
