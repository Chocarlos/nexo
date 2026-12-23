import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, MemoryView, ObservabilityView } from "../../shared/protocol";
import { isMemoryView, isObservabilityView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { RuntimeObservabilityScreen } from "../observability/RuntimeObservabilityScreen";
import { useNexoStore } from "../store";
import { toMemorySnapshot } from "./memoryRuntime";
import { RuntimeMemoryScreen } from "./RuntimeMemoryScreen";

const memory = (over: Partial<MemoryView> = {}): MemoryView => ({
  operational: {
    available: true,
    failures: [{ module: "app.py", signature: "TypeError en total()", fix: "tipar b", confidence: 0.5, observations: 3, stable: true, last_seen: "2026-10-23T10:00:00Z" }],
    repairs: [{ module: "app.py", change: "FILE_WRITE", tests_passed: true, confidence: 0.35, observations: 1, last_seen: "2026-10-23T10:00:00Z" }],
    preferences: [{ key: "effort", value: "high" }],
  },
  risk: [{ module: "app.py", score: 0.8 }],
  dream: { available: true, due: false, last_dream_at: null, seconds_until_due: 300, turns_until_due: 4, reasons: [] },
  index: { available: true, file_count: 12, chunk_count: 40, updated_at: "2026-10-23T09:00:00", truncated: false, semantic_search: true, embedding_backend: "hash" },
  ...over,
});
const observability = (): ObservabilityView => ({
  data_dir: "/data/projects/p",
  activity_log: { available: true, truncated: false, lines: [{ at: "2026-10-23T10:00:00", level: "ERROR", message: "validacion fallida" }] },
  egress: [{ kind: "web", at: "2026-10-23T10:00:00Z", target: "https://docs.python.org/3/", event: "web_fetch", detail: "docs" }],
  provider_egress_scope: "session",
  locks: [{ target: "app.py", owner_job_id: "job_1", mode: "write", state: "locked_write", expires_at: null, expired: false }],
  runs: [{ job_id: "job_1", kind: "task", objective: "Arreglar pagos", status: "completed", model: "coder", tokens: 1234, created_at: "2026-10-23T09:00:00Z", updated_at: "2026-10-23T09:05:00Z" }],
  metrics: { missions_total: 1, missions_completed: 1, missions_failed: 0, missions_blocked: 0, security_blocks: 0, estimated_tokens: 1234, success_rate: 1, average_duration_seconds: 300, models: [{ model: "coder", jobs: 1 }] },
});

const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string) => id);
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: "p".repeat(24), primary_working_directory: `/repo-${id}`, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
const emit = (event: BridgeEvent) => act(() => { for (const receive of listeners) receive(event); });
const reply = (index: number, event: Record<string, unknown>) => {
  const [conversation, , id] = requestView.mock.calls[index];
  emit({ ...event, id, conversation_id: conversation } as BridgeEvent);
};

function setup(features: Record<string, number>) {
  setLanguage("es"); listeners.clear(); requestView.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, messages: [], logs: [], capabilities: { features } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a")] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never, onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Memoria con datos del runtime", () => {
  beforeEach(() => setup({ memory_view: 1 }));

  it("las acciones de memoria viven dentro de la página, bajo los registros, y no como una sección ajena debajo del layout", async () => {
    setup({ memory_view: 1, memory_actions: 1 });
    render(<RuntimeMemoryScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "memory.get")).toBe(true));
    const heading = await screen.findByRole("heading", { name: "Acciones de memoria" });
    expect(heading.closest(".memory-main")).not.toBeNull();
    // Su seccion no puede llamarse `memory-actions`: esa clase es la fila flex de botones del editor de NEXO.md.
    expect(heading.closest(".memory-ops")?.querySelector(".memory-actions-card")).not.toBeNull();
    expect(heading.closest(".memory-actions")).toBeNull();
    expect(document.querySelector(".memory-layout > section.page")).toBeNull();
  });

  it("proyecta la vista real y distingue vacío de no disponible", () => {
    const snapshot = toMemorySnapshot(memory({ risk: [], operational: { available: false, failures: [], repairs: [], preferences: [] }, index: { ...memory().index, available: false } }));
    expect(snapshot.operational).toBeUndefined();
    expect(snapshot.index).toBeUndefined();
    expect(snapshot.loaded).toBe(true);
    expect(toMemorySnapshot(memory()).risk).toEqual([{ module: "app.py", score: 80 }]);
    expect(isMemoryView(memory())).toBe(true);
    expect(isMemoryView(memory({ risk: [{ module: "x", score: 2 }] }))).toBe(false);
  });

  it("pide memory.get de la conversación activa y pinta patrones, riesgo, dream e índice", async () => {
    render(<RuntimeMemoryScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "memory.get"]);
    reply(0, { type: "memory.snapshot", memory: memory() });
    expect(await screen.findByText("TypeError en total()")).toBeTruthy();
    expect(screen.getByText("app.py → tipar b")).toBeTruthy();
    expect(screen.getByText("Tests correctos")).toBeTruthy();
    expect(screen.getByText("Esfuerzo preferido")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Auto Dream" }));
    expect(screen.getByText("en 5 minutos")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Índice local y RAG" }));
    expect(screen.getAllByText("12").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Actualizar" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
  });

  it("con datos vacíos dice que no hay registros; una respuesta inválida es un error", async () => {
    render(<RuntimeMemoryScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    reply(0, { type: "memory.snapshot", memory: memory({ operational: { available: true, failures: [], repairs: [], preferences: [] }, risk: [] }) });
    expect((await screen.findAllByText("Sin registros todavía en este proyecto.")).length).toBe(3);
    fireEvent.click(screen.getByRole("button", { name: "Actualizar" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    reply(1, { type: "memory.snapshot", memory: { ...memory(), risk: "x" } });
    expect((await screen.findByRole("alert")).textContent).toContain("no cumple el contrato");
  });

  it("sin la feature no pide nada y mantiene «No disponible todavía»", () => {
    setup({});
    render(<RuntimeMemoryScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
  });
});

describe("Observabilidad con historial del proyecto", () => {
  it("sin la feature conserva las fuentes no disponibles y no pide nada", () => {
    setup({});
    render(<RuntimeObservabilityScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getByText("activity.log histórico")).toBeTruthy();
  });

  it("con la feature pinta activity.log, egreso, locks, ejecuciones y uso por modelo", async () => {
    setup({ observability_view: 1 });
    render(<RuntimeObservabilityScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "observability.get"]);
    reply(0, { type: "observability.snapshot", observability: observability() });
    expect(await screen.findByText("validacion fallida")).toBeTruthy();
    expect(screen.getByText("https://docs.python.org/3/")).toBeTruthy();
    expect(screen.getByText("Escritura")).toBeTruthy();
    expect(screen.getByText("Arreglar pagos")).toBeTruthy();
    expect(screen.getByText("1 ejecución")).toBeTruthy();
    expect(screen.queryByText("Fuentes que el bridge aún no expone")).toBeNull();
  });

  it("el validador rechaza locks con token y escalas imposibles", () => {
    expect(isObservabilityView(observability())).toBe(true);
    const leaked = observability();
    (leaked.locks[0] as Record<string, unknown>).lock_token = "secret";
    expect(isObservabilityView(leaked)).toBe(false);
    expect(isObservabilityView({ ...observability(), metrics: { ...observability().metrics, success_rate: 3 } })).toBe(false);
    expect(isObservabilityView({ ...observability(), provider_egress_scope: "global" })).toBe(false);
  });
});
