import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, TurnModeState } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { TurnModeSection } from "./TurnModeSection";
import { SettingsScreen } from "../screens/SettingsScreen";

const listeners = new Set<(event: BridgeEvent) => void>();
const request = vi.fn((_conversation: string, _kind: string, _args: Record<string, unknown>, id: string) => id);
const auto: TurnModeState = { control: "auto", pinned_mode: null, effective_mode: null };
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });

function emit(event: BridgeEvent) { act(() => { useNexoStore.getState().applyEvent(event); for (const receive of listeners) receive(event); }); }
function reply(index: number, mode: TurnModeState, overrideId?: string) { const [conversation, , , id] = request.mock.calls[index]; emit({ type: "mode.changed", id: overrideId ?? id, conversation_id: conversation, mode }); }
async function load(mode = auto) { await waitFor(() => expect(request).toHaveBeenCalledTimes(1)); reply(0, mode); return screen.findByRole("combobox", { name: "Enfoque de respuesta" }); }

beforeEach(() => {
  setLanguage("es"); listeners.clear(); request.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, turnInFlight: false, sendPending: false, messages: [], capabilities: { features: { response_modes: 1 } } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a"), summary("b")] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { requestResponseMode: request as never, onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {} };
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

it("reads the confirmed focus and waits for its own save response", async () => {
  render(<TurnModeSection />);
  const select = await load() as HTMLSelectElement;
  fireEvent.change(select, { target: { value: "revision" } });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1].slice(0, 3)).toEqual(["a", "mode.set", { control: "pinned", mode: "revision" }]);
  expect(select.value).toBe("auto");
  reply(1, { control: "pinned", pinned_mode: "depuracion", effective_mode: null }, "foreign-id");
  expect(select.value).toBe("auto");
  reply(1, { control: "pinned", pinned_mode: "revision", effective_mode: "explicacion" });
  await waitFor(() => expect(select.value).toBe("revision"));
  expect(screen.getByText("Último enfoque usado: Explicación")).toBeTruthy();
});

it.each(["busy", "error"] as const)("keeps the confirmed choice and chat state on mode %s", async (kind) => {
  render(<TurnModeSection />);
  const select = await load({ control: "pinned", pinned_mode: "revision", effective_mode: null }) as HTMLSelectElement;
  fireEvent.change(select, { target: { value: "auto" } });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  act(() => { const s = useNexoStore.getState(); useNexoStore.setState({ turnInFlight: true, sendPending: true, conversationsById: { ...s.conversationsById, a: { ...s.conversationsById.a, turnInFlight: true, sendPending: true } } }); });
  emit(kind === "busy" ? { type: "busy", id: request.mock.calls[1][3], conversation_id: "a" } : { type: "error", id: request.mock.calls[1][3], conversation_id: "a", message: "controlled failure" });
  expect((await screen.findByRole("alert")).textContent).toContain(kind === "busy" ? "La conversación está ocupada" : "No se pudo confirmar el enfoque");
  expect(select.value).toBe("revision");
  expect(useNexoStore.getState().turnInFlight).toBe(true);
  expect(useNexoStore.getState().sendPending).toBe(true);
  expect(useNexoStore.getState().messages).toHaveLength(0);
});

it("drops late results after switching conversation and cleans listeners", async () => {
  const { unmount } = render(<TurnModeSection />);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  act(() => useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "b", conversations: [summary("a"), summary("b")] }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  reply(0, { control: "pinned", pinned_mode: "revision", effective_mode: "revision" });
  expect(screen.queryByRole("combobox")).toBeNull();
  reply(1, auto);
  expect((await screen.findByRole("combobox") as HTMLSelectElement).value).toBe("auto");
  unmount(); expect(listeners.size).toBe(0);
});

it("does not offer a fake control when the peer lacks the feature", () => {
  useNexoStore.setState({ capabilities: { features: {} } as never });
  render(<TurnModeSection />);
  expect(screen.getByText("Este runtime no permite fijar el enfoque desde Desktop.")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it("reaches the backend through the actual General settings entry", async () => {
  render(<SettingsScreen />);
  fireEvent.click(screen.getByRole("button", { name: "General" }));
  const select = await load({ control: "pinned", pinned_mode: "explicacion", effective_mode: null }) as HTMLSelectElement;
  expect(select.value).toBe("explicacion");
});
