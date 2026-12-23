// Regresion de la auditoria UX independiente de la Ola 8: el filtro MCP anunciaba una bandeja «futura» cuando la cola
// persistida (con las solicitudes de herramientas MCP) ya estaba montada, y el contador decia «0 pendientes» aparte de ella.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApprovalItem, BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { InboxScreen } from "./InboxScreen";

const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const summary: ConversationSummary = { conversation_id: "a", title: "A", project_id: "p".repeat(24), primary_working_directory: "/repo", permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null };
const emit = (event: Record<string, unknown>) => act(() => { for (const receive of listeners) receive(event as unknown as BridgeEvent); });
const mcpRequest: ApprovalItem = { id: "mcp_1", source: "mcp", risk: "high", summary: "Llamar a workspace-tools/echo", created_at: "2026-10-29T08:00:00Z", project_id: "p".repeat(24), job_id: null } as unknown as ApprovalItem;

function setup(features: Record<string, number>, language: "es" | "en" = "es") {
  setLanguage(language); listeners.clear(); requestView.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, capabilities: { features } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never,
    onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
beforeEach(() => setup({ approvals: 1 }));
afterEach(() => { cleanup(); setLanguage("es"); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Bandeja con la cola persistida", () => {
  it("el filtro MCP remite a la cola persistida en lugar de prometer una bandeja futura", () => {
    render(<InboxScreen />);
    fireEvent.click(screen.getByRole("radio", { name: "MCP" }));
    expect(screen.getByText(/Las solicitudes de herramientas MCP externas están en la cola persistida de la derecha/u)).toBeTruthy();
    expect(screen.queryByText(/llegarán|bridge 0\.7/u)).toBeNull();
  });

  it("sin la capacidad de aprobaciones conserva la nota de CLI, también sin prometer nada futuro", () => {
    setup({});
    render(<InboxScreen />);
    fireEvent.click(screen.getByRole("radio", { name: "MCP" }));
    expect(screen.getByText(/se deciden desde la CLI o la API local/u)).toBeTruthy();
    expect(screen.queryByText(/llegarán|bridge 0\.7/u)).toBeNull();
  });

  it("muestra cuántas solicitudes persistidas hay, aparte de las aprobaciones de las conversaciones", async () => {
    render(<InboxScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "approval.list")).toBe(true));
    const [conversation, , id] = requestView.mock.calls.find((call) => call[1] === "approval.list")!;
    expect(screen.getByText("0 pendientes")).toBeTruthy();
    expect(screen.queryByText(/en la cola persistida/u)).toBeNull();
    expect(screen.getByText(/No hay nada pendiente/u)).toBeTruthy();
    emit({ type: "approval.list.result", id, conversation_id: conversation, items: [mcpRequest] });
    expect(await screen.findByText("+ 1 en la cola persistida")).toBeTruthy();
    expect(screen.getByText("0 pendientes")).toBeTruthy();
    // El lateral no puede decir «No hay nada pendiente» con una solicitud real en la cola de la derecha.
    expect(screen.queryByText(/No hay nada pendiente/u)).toBeNull();
    expect(screen.getByText("No hay aprobaciones de conversaciones pendientes; la cola persistida de la derecha sí tiene solicitudes.")).toBeTruthy();
  });

  it("no deja un «+ N» obsoleto cuando la conversación activa desaparece y la cola se desmonta", async () => {
    render(<InboxScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "approval.list")).toBe(true));
    const [conversation, , id] = requestView.mock.calls.find((call) => call[1] === "approval.list")!;
    emit({ type: "approval.list.result", id, conversation_id: conversation, items: [mcpRequest] });
    expect(await screen.findByText("+ 1 en la cola persistida")).toBeTruthy();

    // Sin conversación activa no hay cola montada que respalde la cifra.
    act(() => { useNexoStore.setState({ activeConversationId: null }); });
    expect(screen.queryByText(/en la cola persistida/u)).toBeNull();
    expect(screen.getByText("0 pendientes")).toBeTruthy();
  });

  it("no repite un «Elige una aprobación» cuando no hay nada seleccionable", () => {
    render(<InboxScreen />);
    expect(screen.queryByText(/Elige una aprobación|Pick an approval/u)).toBeNull();
  });

  it("en inglés usa los mismos mensajes", () => {
    setup({ approvals: 1 }, "en");
    render(<InboxScreen />);
    fireEvent.click(screen.getByRole("radio", { name: "MCP" }));
    expect(screen.getByText(/External MCP tool requests are in the persisted queue on the right/u)).toBeTruthy();
    expect(screen.queryByText(/will show up here/u)).toBeNull();
  });
});
