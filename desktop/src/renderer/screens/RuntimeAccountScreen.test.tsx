import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, DiagnosticsView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { licenseSnapshot, RuntimeAccountScreen } from "./RuntimeAccountScreen";

const view = (license: Partial<DiagnosticsView["license"]> = {}): DiagnosticsView => ({
  nexo_version: "0.1.0", protocol_version: "0.7.0", project_root: "/repo", data_dir: "/data/p",
  license: { edition: "free", status: "free", source: "default_free", expires_at: null, degraded_to_free: false, enforcement: "advisory", ...license },
  isolation: { available: false, kind: "none", provider: "none", real: false, reason: "sin docker", risk_profile: "default" },
  api: { host: "127.0.0.1", port: 7654, listening: false }, updates: { current_version: "0.1.0", check_available: false },
});

const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const summary: ConversationSummary = { conversation_id: "a", title: "a", project_id: "p".repeat(24), primary_working_directory: "/repo", permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null };
// Algunas sondas envian cargas malformadas a proposito para ejercitar el validador de la vista.
const emit = (event: Record<string, unknown>) => act(() => { for (const receive of listeners) receive(event as unknown as BridgeEvent); });
const replyTo = (index: number, event: Record<string, unknown>) => {
  const [conversation, , id] = requestView.mock.calls[index];
  emit({ ...event, id, conversation_id: conversation });
};

function setup(features: Record<string, number>, language: "es" | "en" = "es") {
  setLanguage(language); listeners.clear(); requestView.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, messages: [], logs: [], activities: [], capabilities: { features } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never, listCommands: vi.fn(), requestStatus: vi.fn(), listCredentials: vi.fn(), requestConversation: vi.fn(),
    onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
afterEach(() => { cleanup(); setLanguage("es"); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Cuenta y licencia con la licencia del motor", () => {
  it("pide diagnostics.get, muestra la lectura en curso y después la licencia real", async () => {
    setup({ diagnostics_view: 1 });
    render(<RuntimeAccountScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "diagnostics.get"]);
    expect(screen.getByRole("status").textContent).toContain("Leyendo el estado de la licencia…");
    expect(screen.queryByText("No se pudo leer el estado de la licencia")).toBeNull();

    replyTo(0, { type: "diagnostics.snapshot", diagnostics: view({ edition: "professional", status: "active", expires_at: "2027-07-03T00:00:00Z", enforcement: "enforced" }) });
    expect(await screen.findByText("2027-07-03T00:00:00Z")).toBeTruthy();
    expect(screen.getByText("enforced")).toBeTruthy();
    const kpis = screen.getByRole("region", { name: "Resumen de cuenta y licencia" });
    expect(within(kpis).getByText("professional")).toBeTruthy();
    expect(screen.queryByText("La aplicación aún no lee tu licencia")).toBeNull();
    expect(screen.queryByText("No se pudo leer el estado de la licencia")).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("in English it reads the same view and labels the real edition", async () => {
    setup({ diagnostics_view: 1 }, "en");
    render(<RuntimeAccountScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("status").textContent).toContain("Reading the license state…");

    replyTo(0, { type: "diagnostics.snapshot", diagnostics: view() });
    expect(await screen.findByText("advisory")).toBeTruthy();
    expect(screen.getByText("Effective edition:")).toBeTruthy();
    expect(screen.queryByText("The license state could not be read")).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("sin la capacidad del motor no pide nada y el aviso es veraz", () => {
    setup({});
    render(<RuntimeAccountScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getByText("No se pudo leer el estado de la licencia")).toBeTruthy();
    expect(screen.queryByText(/aún no lee tu licencia|todavía no expone/u)).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("without the engine capability nothing is requested and the notice is accurate", () => {
    setup({}, "en");
    render(<RuntimeAccountScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getByText("The license state could not be read")).toBeTruthy();
    expect(screen.queryByText(/does not read your license|does not expose license/u)).toBeNull();
  });

  it("una carga fuera de contrato no se pinta como licencia: queda el aviso", async () => {
    setup({ diagnostics_view: 1 });
    render(<RuntimeAccountScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    replyTo(0, { type: "diagnostics.snapshot", diagnostics: { ...view({ edition: "enterprise" }), api: { host: "0.0.0.0", port: 7654, listening: true } } });
    expect(await screen.findByText("No se pudo leer el estado de la licencia")).toBeTruthy();
    expect(screen.queryByText("enterprise")).toBeNull();
  });

  it("licenseSnapshot informa la edición efectiva y no inventa la declarada", () => {
    expect(licenseSnapshot({ edition: "free", status: "expired", source: "file", expires_at: "2026-01-01T00:00:00Z", degraded_to_free: true, enforcement: "enforced" }))
      .toEqual({ status: "expired", effectiveEdition: "free", expiresAt: "2026-01-01T00:00:00Z", enforcementMode: "enforced", degradedToFree: true });
  });
});
