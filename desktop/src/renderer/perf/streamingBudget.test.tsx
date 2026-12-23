import "../i18n";
import { performance } from "node:perf_hooks";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationHistoryEvent, ConversationSummary, TokenEvent } from "../../shared/protocol";
import type { MessageBubbleProps } from "../components/MessageBubble";
import { ChatStream } from "../components/ChatStream";
import { useNexoStore } from "../store";

const HISTORY_MESSAGES = 2_000;
const TOKEN_EVENTS = 500;
const MAX_MOUNTED_ROWS = 80;
const REDUCER_PASSES = 5;
// Mejor de cinco tras calentamiento: margen amplio para Windows/Linux con CI lenta.
const REDUCER_BUDGET_MS = 500;
const VIEWPORT_HEIGHT = 600;
const ROW_HEIGHT = 120;
const CONVERSATION_ID = "perf-conversation";
const TURN_ID = "perf-turn";

const bubbleRenders = vi.hoisted(() => new Map<string, number>());
vi.mock("../components/MessageBubble", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../components/MessageBubble")>();
  const { memo } = await import("react");
  // Instrumenta el cuerpo real, dentro de la misma frontera memoizada. Un wrapper
  // exterior contaría visitas del padre aunque React evitara renderizar la burbuja.
  const original = actual.MessageBubble as unknown as {
    type: (props: MessageBubbleProps) => ReactNode;
    compare: ((prev: MessageBubbleProps, next: MessageBubbleProps) => boolean) | null;
  };
  return {
    ...actual,
    MessageBubble: memo(function MeasuredMessageBubble(props: MessageBubbleProps) {
      const id = props.message.id;
      bubbleRenders.set(id, (bubbleRenders.get(id) ?? 0) + 1);
      return original.type(props);
    }, original.compare ?? undefined),
  };
});

const initialState = useNexoStore.getInitialState();
const summary: ConversationSummary = {
  conversation_id: CONVERSATION_ID, title: "Presupuesto de rendimiento", project_id: null,
  primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
  model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", archived_at: null,
};
const history: ConversationHistoryEvent["messages"] = Array.from({ length: HISTORY_MESSAGES }, (_, index) => ({
  role: index % 2 === 0 ? "user" : "assistant",
  content: `Mensaje de historial ${index}`,
}));
const tokens: TokenEvent[] = Array.from({ length: TOKEN_EVENTS }, () => ({
  type: "token", conversation_id: CONVERSATION_ID, turn_id: TURN_ID, draft_seq: 0, text: "x",
}));

function apply(event: BridgeEvent): void {
  useNexoStore.getState().applyEvent(event);
}

function loadHistory(startTurn = false): void {
  useNexoStore.setState(initialState, true);
  apply({ type: "conversation.catalog", conversations: [summary], active_conversation_id: CONVERSATION_ID });
  apply({ type: "conversation.history", conversation_id: CONVERSATION_ID, messages: history });
  expect(useNexoStore.getState().messages).toHaveLength(HISTORY_MESSAGES);
  if (startTurn) apply({ type: "turn.start", conversation_id: CONVERSATION_ID, turn_id: TURN_ID });
}

function mockViewport(): void {
  const scrollTops = new WeakMap<HTMLElement, number>();
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(VIEWPORT_HEIGHT);
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(() => useNexoStore.getState().messages.length * ROW_HEIGHT);
  vi.spyOn(HTMLElement.prototype, "scrollTop", "get").mockImplementation(function (this: HTMLElement) {
    return scrollTops.get(this) ?? 0;
  });
  vi.spyOn(HTMLElement.prototype, "scrollTop", "set").mockImplementation(function (this: HTMLElement, value: number) {
    scrollTops.set(this, Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)));
  });
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("cv-scroll") ? VIEWPORT_HEIGHT : ROW_HEIGHT;
  });
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(700);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const height = this.classList.contains("cv-scroll") ? VIEWPORT_HEIGHT : ROW_HEIGHT;
    return { x: 0, y: 0, top: 0, left: 0, right: 700, bottom: height, width: 700, height, toJSON: () => ({}) };
  });
  // jsdom no calcula geometría. Se conserva el virtualizador real y se simula
  // únicamente un viewport fijo; no se sustituyen sus rangos ni filas montadas.
  vi.stubGlobal("ResizeObserver", class {
    observe(): void { /* Geometría fija durante la prueba. */ }
    unobserve(): void { /* Sin mediciones pendientes. */ }
    disconnect(): void { /* Sin observaciones persistentes. */ }
  });
}

beforeEach(() => {
  bubbleRenders.clear();
  useNexoStore.setState(initialState, true);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  useNexoStore.setState(initialState, true);
});

describe("presupuestos de streaming y transcripción", () => {
  it("500 tokens con 2000 mensajes no re-renderizan ninguna burbuja histórica montada", () => {
    mockViewport();
    loadHistory(true);
    const historicalReferences = useNexoStore.getState().messages.slice(0, HISTORY_MESSAGES);
    const { container } = render(<ChatStream />);
    const log = screen.getByRole("log");
    // El navegador emite scroll al fijar scrollTop; jsdom requiere el evento
    // explícito para que el virtualizador monte también el mensaje en curso.
    act(() => {
      log.scrollTop = log.scrollHeight;
      fireEvent.scroll(log);
    });
    const before = new Map([...bubbleRenders].filter(([id]) => id.startsWith("history-")));
    const liveId = useNexoStore.getState().messages.at(-1)!.id;
    const liveBefore = bubbleRenders.get(liveId) ?? 0;
    expect(before.size).toBeGreaterThan(0);
    expect(liveBefore).toBeGreaterThan(0);

    // Un act por evento obliga a React a procesar 500 actualizaciones distintas.
    for (const token of tokens) act(() => apply(token));

    const after = new Map([...bubbleRenders].filter(([id]) => id.startsWith("history-")));
    expect(after).toEqual(before);
    // Presupuesto, no igualdad: como mucho un render por token. Agrupar tokens
    // (p. ej. por frame) es una mejora legítima y no debe romper la prueba; el
    // texto final comprueba que el mensaje en curso sí se actualizó.
    const liveRenders = (bubbleRenders.get(liveId) ?? 0) - liveBefore;
    expect(liveRenders).toBeGreaterThan(0);
    expect(liveRenders).toBeLessThanOrEqual(TOKEN_EVENTS);
    expect(container.querySelector(".cv-stream")?.textContent).toBe("x".repeat(TOKEN_EVENTS));
    const messages = useNexoStore.getState().messages;
    expect(messages).toHaveLength(HISTORY_MESSAGES + 1);
    expect(messages.at(-1)).toMatchObject({ turnId: TURN_ID, draftText: "x".repeat(TOKEN_EVENTS) });
    for (const [index, reference] of historicalReferences.entries()) expect(messages[index]).toBe(reference);
    console.info(`[perf] historial=${HISTORY_MESSAGES}; tokens=${TOKEN_EVENTS}; burbujas históricas observadas=${before.size}; re-renders históricos=0; renders en vivo=${liveRenders}`);
  }, 15_000);

  it("el reducer procesa 500 tokens en menos de 500 ms (mejor de 5 pasadas)", () => {
    // Calienta JIT y caches con la misma carga; hidratación y asserts no se cronometran.
    loadHistory(true);
    for (const token of tokens) apply(token);
    const samples: number[] = [];
    for (let pass = 0; pass < REDUCER_PASSES; pass += 1) {
      loadHistory(true);
      const applyEvent = useNexoStore.getState().applyEvent;
      const start = performance.now();
      for (const token of tokens) applyEvent(token);
      samples.push(performance.now() - start);
      expect(useNexoStore.getState().messages.at(-1)).toMatchObject({ draftText: "x".repeat(TOKEN_EVENTS) });
    }
    const best = Math.min(...samples);
    console.info(`[perf] reducer ${TOKEN_EVENTS} tokens/${HISTORY_MESSAGES} mensajes: pasadas ms=[${samples.map((sample) => sample.toFixed(3)).join(", ")}]; mejor=${best.toFixed(3)} ms; presupuesto=${REDUCER_BUDGET_MS} ms`);
    expect(best).toBeLessThan(REDUCER_BUDGET_MS);
  });

  it("2000 mensajes montan menos de 80 filas al inicio, en medio y al final", () => {
    mockViewport();
    loadHistory();
    const { container } = render(<ChatStream />);
    const log = screen.getByRole("log");
    const counts: number[] = [];
    const indices: number[] = [];
    for (const position of [0, HISTORY_MESSAGES * ROW_HEIGHT / 2, HISTORY_MESSAGES * ROW_HEIGHT]) {
      act(() => {
        log.scrollTop = position;
        fireEvent.scroll(log);
      });
      const rows = container.querySelectorAll(".cv-item");
      counts.push(rows.length);
      expect(rows.length).toBeGreaterThan(0);
      expect(rows.length).toBeLessThan(MAX_MOUNTED_ROWS);
      expect(container.querySelector(".cv-virtual-space")).not.toBeNull();
      expect(container.querySelectorAll(".cv-item-virtual")).toHaveLength(rows.length);
      indices.push(Number(rows[0].getAttribute("data-index")));
    }
    // Evita que pase un virtualizador vacío o uno que nunca cambie de ventana.
    expect(indices[0]).toBe(0);
    expect(indices[1]).toBeGreaterThan(500);
    expect(indices[2]).toBeGreaterThan(1_900);
    expect(container.querySelector(`[data-index="${HISTORY_MESSAGES - 1}"]`)).not.toBeNull();
    console.info(`[perf] virtualización ${HISTORY_MESSAGES} mensajes: filas inicio/medio/final=[${counts.join(", ")}]; máximo=${Math.max(...counts)}; presupuesto<${MAX_MOUNTED_ROWS}`);
  });
});
