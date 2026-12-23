import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it } from "vitest";
import type { BridgeEvent, ConversationSummary, TurnRoutingEvent } from "../../shared/protocol";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { LayersPanel } from "./LayersPanel";

const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
const routing: TurnRoutingEvent = { type: "turn.routing", conversation_id: "a", turn_id: "t1", requested_model_id: "auto", effective_model_id: "ollama:local", fallback_chain: ["local_default"], reasons: [], cloud_used: false, cloud_status: "none", pinned_mode: "revision", effective_mode: "revision", mode_observed: true, data_sent: [], call_count: 1, truncated: false };
const emit = (event: BridgeEvent) => act(() => useNexoStore.getState().applyEvent(event));
beforeEach(() => {
  setLanguage("es");
  useNexoStore.setState({ activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {} });
  emit({ type: "conversation.catalog", conversations: [summary("a"), summary("b")], active_conversation_id: "a" });
});
afterEach(cleanup);

it("renders the production routing writer through the actual Layers panel", () => {
  render(<LayersPanel conversationId="a" />);
  expect(screen.queryByRole("region", { name: "Modelos y nube del turno" })).toBeNull();
  emit({ type: "turn.start", conversation_id: "a", turn_id: "t1" }); emit(routing);
  const panel = screen.getByRole("region", { name: "Modelos y nube del turno" });
  expect(within(panel).getByText("ollama:local")).toBeTruthy();
  expect(within(panel).getByText("Revisión · fijado")).toBeTruthy();
  expect(within(panel).getByText("Sin intentos de modelo cloud registrados")).toBeTruthy();
});

it("does not retain a prior route after a new turn or accept late foreign facts", () => {
  render(<LayersPanel conversationId="a" />);
  emit({ type: "turn.start", conversation_id: "a", turn_id: "t1" }); emit(routing);
  emit({ type: "turn.start", conversation_id: "a", turn_id: "t2" }); emit(routing);
  emit({ ...routing, conversation_id: "b" });
  expect(screen.queryByRole("region", { name: "Modelos y nube del turno" })).toBeNull();
  emit({ ...routing, turn_id: "t2", cloud_used: true, cloud_status: "unconfirmed", data_sent: ["prompt_text", "attachments"], truncated: true });
  expect(screen.getByText(/no se puede confirmar la recepción/u)).toBeTruthy();
  expect(screen.getByText("Categorías en las solicitudes: mensajes, adjuntos")).toBeTruthy();
  expect(screen.getByText(/La lista está recortada/u)).toBeTruthy();
});

it("distinguishes configured focus and a provider still awaiting approval", () => {
  render(<LayersPanel conversationId="a" />);
  emit({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
  emit({ ...routing, effective_model_id: "none", requested_model_id: "unknown", mode_observed: false, call_count: 0, fallback_chain: [], pinned_mode: null });
  expect(screen.getByText("Sin llamadas de modelo registradas")).toBeTruthy();
  expect(screen.getByText("Enfoque configurado")).toBeTruthy();
  expect(screen.queryByText("Enfoque observado")).toBeNull();
  emit({ ...routing, cloud_status: "awaiting_approval" });
  expect(screen.getByText("Espera aprobación antes de contactar al proveedor")).toBeTruthy();
});
