import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, MissionCatalog } from "../../shared/protocol";
import { isMissionCatalog, isMissionReport } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { HomeMissions } from "./HomeMissions";

const row = (id: string, over: Partial<MissionCatalog["missions"][number]> = {}): MissionCatalog["missions"][number] => ({
  conversation_id: "a", conversation_title: "Proyecto A", archived: false, mission_id: `mission_${id.padStart(12, "0")}`,
  goal: `Objetivo ${id}`, status: "completed", updated_at: "2026-10-23T10:00:00+00:00", active: false, ...over,
});
const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const activateConversation = vi.fn();
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: null, primary_working_directory: `/repo-${id}`, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
const emit = (event: Record<string, unknown>) => act(() => { for (const receive of listeners) receive(event as unknown as BridgeEvent); });
const replyTo = (index: number, event: Record<string, unknown>) => {
  const [conversation, , id] = requestView.mock.calls[index];
  emit({ ...event, id, conversation_id: conversation });
};

function setup(features: Record<string, number>) {
  setLanguage("es"); listeners.clear(); requestView.mockClear(); activateConversation.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, messages: [], logs: [], activities: [], capabilities: { features } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: null, conversations: [summary("a")] });
  useNexoStore.setState({ activateConversation });
  useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0 });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never,
    onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
beforeEach(() => setup({ mission_catalog: 1 }));
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Inicio: catálogo global de misiones", () => {
  it("lista misiones de todas las conversaciones, pagina y abre la conversación", async () => {
    render(<HomeMissions />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "mission.list"]);
    expect(requestView.mock.calls[0][3]).toEqual({ offset: 0, limit: 20 });
    replyTo(0, { type: "mission.catalog", catalog: { missions: [row("1"), row("2", { conversation_id: "b", conversation_title: "Proyecto B", archived: true, status: "cancelled" })], next_offset: 2, truncated: false } });
    expect(await screen.findByText("Objetivo 1")).toBeTruthy();
    expect(screen.getByText("Completada")).toBeTruthy();
    expect(screen.getByText("Cancelada")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Abrir conversación" })[1]).toHaveProperty("disabled", true);
    fireEvent.click(screen.getByRole("button", { name: "Cargar más" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1][3]).toEqual({ offset: 2, limit: 20 });
    replyTo(1, { type: "mission.catalog", catalog: { missions: [row("3")], next_offset: null, truncated: false } });
    expect(await screen.findByText("Objetivo 3")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Cargar más" })).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "Abrir conversación" })[0]);
    expect(activateConversation).toHaveBeenCalledWith("a");
    expect(useUiStore.getState().route).toBe("conversation");
  });

  it("descarga el informe pedido con la conversación dueña de la misión", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const createObjectURL = vi.fn(() => "blob:x"); const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    render(<HomeMissions />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    replyTo(0, { type: "mission.catalog", catalog: { missions: [row("7")], next_offset: null, truncated: false } });
    fireEvent.click(await screen.findByRole("button", { name: "Descargar el informe de la misión Objetivo 7" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1].slice(0, 2)).toEqual(["a", "mission.report.get"]);
    expect(requestView.mock.calls[1][3]).toEqual({ mission_id: "mission_000000000007" });
    replyTo(1, { type: "mission.report", report: { filename: "nexo-mission-mission_000000000007.md", content: "# Informe", truncated: false } });
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    click.mockRestore();
  });

  it("valida el DTO y sin la feature no pide nada ni pinta la sección", () => {
    expect(isMissionCatalog({ missions: [row("1")], next_offset: null, truncated: false })).toBe(true);
    expect(isMissionCatalog({ missions: [{ ...row("1"), mission_id: "../x" }], next_offset: null, truncated: false })).toBe(false);
    expect(isMissionReport({ filename: "../evil.md", content: "x", truncated: false })).toBe(false);
    setup({});
    render(<HomeMissions />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.queryByRole("region", { name: "Misiones" })).toBeNull();
  });
});


it("reanuda y cancela la misión seleccionada con la conversación dueña y libera listeners al salir", async () => {

  setup({ mission_catalog: 1, mission_controls: 1 });

  const view = render(<HomeMissions />);

  await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));

  replyTo(0, { type: "mission.catalog", catalog: { missions: [row("9", { status: "blocked", conversation_id: "b" })], next_offset: null, truncated: false } });

  fireEvent.click(await screen.findByRole("button", { name: "Reanudar misión" }));

  await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));

  expect(requestView.mock.calls[1].slice(0, 2)).toEqual(["b", "mission.resume"]);

  replyTo(1, { type: "mission.resume.result", mission_id: "mission_000000000009", job_id: "job_000000000009", status: "running" });

  await waitFor(() => expect(requestView).toHaveBeenCalledTimes(3));

  replyTo(2, { type: "mission.catalog", catalog: { missions: [row("9", { status: "executing", conversation_id: "b", active: true })], next_offset: null, truncated: false } });

  fireEvent.click(await screen.findByRole("button", { name: "Cancelar misión" }));

  await waitFor(() => expect(requestView).toHaveBeenCalledTimes(4));

  expect(requestView.mock.calls[3].slice(0, 2)).toEqual(["b", "mission.cancel"]);

  expect(requestView.mock.calls[3][3]).toEqual({ mission_id: "mission_000000000009" });

  view.unmount();

  expect(listeners.size).toBe(0);

});
