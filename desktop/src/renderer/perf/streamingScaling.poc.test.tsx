// POC reproducible de escalado de streaming y virtualizacion del transcript (NEXO-p0w / ADR 0003).
// Complementa streamingBudget.test.tsx (presupuestos con limite) midiendo COMO ESCALA el coste con el
// tamano del historial y del borrador, y cuanto cuesta el salto de borrador (texto plano) a mensaje
// final (Markdown). Las aserciones son solo estructurales (texto exacto, referencias historicas
// conservadas, filas montadas acotadas): los tiempos se REGISTRAN, no se limitan, porque dependen de
// la maquina. Ejecutar y guardar el resultado:
//   $env:NEXO_POC_OUT = "<ruta>/poc.json"; npx vitest run src/renderer/perf/streamingScaling.poc.test.tsx
// LIMITE: jsdom no maqueta ni pinta; esto mide logica de reducer, reconciliacion de React y rangos del
// virtualizador, NO el arranque de Electron, el sidecar ni el frame rate real del navegador.
import "../i18n";
import { writeFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationHistoryEvent, ConversationSummary, TokenEvent } from "../../shared/protocol";
import { ChatStream } from "../components/ChatStream";
import { Markdown } from "../components/Markdown";
import { useNexoStore } from "../store";

const CONVERSATION_ID = "poc-conversation";
const TURN_ID = "poc-turn";
const VIEWPORT_HEIGHT = 600;
const ROW_HEIGHT = 120;
const MAX_MOUNTED_ROWS = 80;
const HISTORY_SIZES = [500, 2_000, 10_000] as const;
const TOKEN_COUNTS = [500, 2_000, 5_000] as const;
const MARKDOWN_SIZES = [1_000, 10_000, 50_000] as const;
const REDUCER_PASSES = 3;

const initialState = useNexoStore.getInitialState();
const results: Record<string, unknown> = {
  meta: { node: process.version, platform: process.platform, runner: "vitest + jsdom", note: "jsdom: sin layout ni paint; no mide Electron" },
};

const summary: ConversationSummary = {
  conversation_id: CONVERSATION_ID, title: "POC de escalado", project_id: null, primary_working_directory: null,
  permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
  queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", archived_at: null,
};
const historyOf = (size: number): ConversationHistoryEvent["messages"] =>
  Array.from({ length: size }, (_, index) => ({ role: index % 2 === 0 ? "user" : "assistant", content: `Mensaje de historial ${index}` }));
const tokenOf = (text: string): TokenEvent => ({ type: "token", conversation_id: CONVERSATION_ID, turn_id: TURN_ID, draft_seq: 0, text });
const apply = (event: BridgeEvent): void => useNexoStore.getState().applyEvent(event);

function load(size: number, startTurn: boolean): void {
  useNexoStore.setState(initialState, true);
  apply({ type: "conversation.catalog", conversations: [summary], active_conversation_id: CONVERSATION_ID });
  apply({ type: "conversation.history", conversation_id: CONVERSATION_ID, messages: historyOf(size) });
  if (startTurn) apply({ type: "turn.start", conversation_id: CONVERSATION_ID, turn_id: TURN_ID });
}

function mockViewport(): void {
  const scrollTops = new WeakMap<HTMLElement, number>();
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(VIEWPORT_HEIGHT);
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(() => useNexoStore.getState().messages.length * ROW_HEIGHT);
  vi.spyOn(HTMLElement.prototype, "scrollTop", "get").mockImplementation(function (this: HTMLElement) { return scrollTops.get(this) ?? 0; });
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
  vi.stubGlobal("ResizeObserver", class {
    observe(): void { /* geometria fija */ }
    unobserve(): void { /* sin mediciones pendientes */ }
    disconnect(): void { /* sin observaciones persistentes */ }
  });
}

const median = (values: number[]): number => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
const percentile = (values: number[], p: number): number => [...values].sort((a, b) => a - b)[Math.min(values.length - 1, Math.floor(values.length * p))];
const round = (value: number, digits = 3): number => Number(value.toFixed(digits));

beforeEach(() => { useNexoStore.setState(initialState, true); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); useNexoStore.setState(initialState, true); });
afterAll(() => {
  console.info(`[poc] ${JSON.stringify(results)}`);
  const out = process.env.NEXO_POC_OUT;
  if (out) writeFileSync(out, JSON.stringify(results, null, 2), "utf8");
});

describe("POC de escalado: reducer de tokens", () => {
  it("coste por token del reducer segun historial y longitud del turno", () => {
    const table: Array<Record<string, number>> = [];
    for (const history of HISTORY_SIZES) {
      for (const tokens of TOKEN_COUNTS) {
        const events = Array.from({ length: tokens }, () => tokenOf("tok "));
        const samples: number[] = [];
        for (let pass = 0; pass < REDUCER_PASSES + 1; pass += 1) {
          load(history, true);
          const references = useNexoStore.getState().messages.slice(0, history);
          const applyEvent = useNexoStore.getState().applyEvent;
          const start = performance.now();
          for (const event of events) applyEvent(event);
          const elapsed = performance.now() - start;
          // El primer pase calienta el JIT y no cuenta.
          if (pass > 0) samples.push(elapsed);
          const messages = useNexoStore.getState().messages;
          expect(messages.at(-1)).toMatchObject({ draftText: "tok ".repeat(tokens) });
          // Comparte estructura: ningun mensaje historico se recrea por un token.
          for (const [index, reference] of references.entries()) if (messages[index] !== reference) throw new Error(`mensaje ${index} recreado`);
        }
        const ms = median(samples);
        table.push({ history, tokens, medianMs: round(ms), microsPerToken: round((ms * 1000) / tokens, 2) });
      }
    }
    results.reducer = table;
    expect(table.every((row) => Number.isFinite(row.medianMs))).toBe(true);
  }, 120_000);
});

describe("POC de escalado: virtualizacion", () => {
  it("filas montadas segun el tamano del historial (inicio, medio y final)", () => {
    const table: Array<Record<string, unknown>> = [];
    for (const history of HISTORY_SIZES) {
      mockViewport();
      load(history, false);
      const { container, unmount } = render(<ChatStream />);
      const log = screen.getByRole("log");
      const mounted: number[] = [];
      let lastReachable = false;
      for (const position of [0, (history * ROW_HEIGHT) / 2, history * ROW_HEIGHT]) {
        act(() => { log.scrollTop = position; fireEvent.scroll(log); });
        const rows = container.querySelectorAll(".cv-item");
        mounted.push(rows.length);
        expect(rows.length).toBeGreaterThan(0);
        expect(rows.length).toBeLessThan(MAX_MOUNTED_ROWS);
      }
      lastReachable = container.querySelector(`[data-index="${history - 1}"]`) !== null;
      expect(lastReachable).toBe(true);
      table.push({ history, mountedStartMidEnd: mounted, lastMessageReachable: lastReachable });
      unmount();
      cleanup();
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
    }
    results.virtualization = table;
  }, 60_000);
});

describe("POC de escalado: render de un token en vivo", () => {
  it("latencia por token con 2000 mensajes de historial y 1000 tokens", () => {
    mockViewport();
    load(2_000, true);
    render(<ChatStream />);
    const log = screen.getByRole("log");
    act(() => { log.scrollTop = log.scrollHeight; fireEvent.scroll(log); });
    const event = tokenOf("token ");
    const samples: number[] = [];
    for (let index = 0; index < 1_000; index += 1) {
      const start = performance.now();
      act(() => apply(event));
      samples.push(performance.now() - start);
    }
    expect(useNexoStore.getState().messages.at(-1)).toMatchObject({ draftText: "token ".repeat(1_000) });
    expect(document.querySelector(".cv-stream")?.textContent).toBe("token ".repeat(1_000));
    const head = median(samples.slice(0, 100));
    const tail = median(samples.slice(-100));
    results.liveTokenRender = {
      history: 2_000, tokens: 1_000, p50Ms: round(median(samples)), p95Ms: round(percentile(samples, 0.95)),
      maxMs: round(Math.max(...samples)), first100MedianMs: round(head), last100MedianMs: round(tail),
      growthRatio: round(tail / head, 2),
    };
  }, 120_000);
});

describe("POC de escalado: salto de borrador a Markdown final", () => {
  it("coste de renderizar el mensaje final segun su tamano", () => {
    const paragraph = "Este es un **parrafo** con `codigo` y un [enlace](https://example.com) para medir el parser.\n\n";
    const fence = "```ts\nexport const valor = (n: number) => n * 2;\n```\n\n";
    const table: Array<Record<string, number>> = [];
    for (const size of MARKDOWN_SIZES) {
      let text = "";
      while (text.length < size) text += paragraph + fence;
      text = text.slice(0, size);
      const samples: number[] = [];
      for (let pass = 0; pass < 4; pass += 1) {
        const start = performance.now();
        const view = render(<Markdown text={text} />);
        const elapsed = performance.now() - start;
        if (pass > 0) samples.push(elapsed);
        expect(view.container.textContent?.length ?? 0).toBeGreaterThan(0);
        view.unmount();
      }
      table.push({ chars: size, medianMs: round(median(samples), 2), charsPerMs: Math.round(size / median(samples)) });
    }
    results.markdownFinalize = table;
    expect(table.every((row) => Number.isFinite(row.medianMs))).toBe(true);
  }, 120_000);
});
