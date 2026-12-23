import "../i18n";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AssistantMessage, ChatMessage, UserMessage } from "../store";
import { useNexoStore } from "../store";
import { announcementFor, ChatStream, ChatStreamView } from "./ChatStream";
import { PhasePill } from "./PhasePill";

// Contador de renders de Markdown: prueba que un token nuevo no re-renderiza los
// mensajes anteriores (memoizacion por identidad del mensaje).
const markdownRenders = vi.hoisted(() => ({ count: 0 }));
vi.mock("./Markdown", () => ({
  Markdown: ({ text }: { text: string }) => {
    markdownRenders.count++;
    return <div data-testid="md">{text}</div>;
  },
}));

const user = (id: string, text = `pregunta ${id}`): UserMessage => ({ kind: "user", id, text, attachment_refs: [], createdAt: 1_700_000_000_000 });
const assistant = (id: string, over: Partial<AssistantMessage> = {}): AssistantMessage => ({
  kind: "assistant", id, turnId: `turn-${id}`, draftSeq: 0, draftText: "", finalText: `respuesta ${id}`, status: "ok", streaming: false,
  abandoned: false, phase: null, createdAt: 1_700_000_000_000, phases: [], startedAt: 1_700_000_000_000, endedAt: 1_700_000_001_000, ...over,
});

// jsdom no calcula layout: se fijan alturas y un scrollTop escribible por elemento.
const scrollTops = new WeakMap<Element, number>();
let scrollHeight = 2000;
const clientHeight = 500;

it("muestra la compactacion en vivo y en los pasos del turno", () => {
  const phase = { stage: "compact", message: "", iteration: 0 };
  render(<PhasePill phase={phase} />);
  expect(screen.getByText("Compactando el contexto")).toBeTruthy();
  render(<ChatStreamView messages={[assistant("compact", {
    phases: [{ ...phase, at: 1_700_000_000_000 }],
  })]} />);
  expect(screen.getByRole("button", { name: /Pasos del turno: Compactó el contexto/ })).toBeTruthy();
});

beforeEach(() => {
  markdownRenders.count = 0;
  scrollHeight = 2000;
  Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get: () => scrollHeight });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => clientHeight });
  Object.defineProperty(HTMLElement.prototype, "scrollTop", {
    configurable: true,
    get(this: Element) { return scrollTops.get(this) ?? 0; },
    set(this: Element, value: number) { scrollTops.set(this, value); },
  });
  Element.prototype.scrollIntoView = () => undefined;
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollHeight;
  delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientHeight;
  delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollTop;
  useNexoStore.setState({ messages: [], pendingApproval: null, activeConversationId: null });
});

describe("ChatStream (store)", () => {
  it("preserva los attachment_refs restaurados en el historial", () => {
    useNexoStore.setState({
      messages: [{
        kind: "user",
        id: "history-user",
        text: "",
        createdAt: 1,
        attachment_refs: [{
          attachment_id: "att-history",
          conversation_id: "conversation-a",
          display_name: "informe.pdf",
          mime_type: "application/pdf",
          size_bytes: 8,
          sha256: "a".repeat(64),
          source: "picker",
          extraction_status: "metadata_only",
          created_at: "2026-01-01",
        }],
      }],
    });
    render(<ChatStream />);
    expect(screen.getByText("informe.pdf")).toBeTruthy();
    expect(screen.getByText("Solo metadatos")).toBeTruthy();
  });

  it("pinta la aprobacion en linea pendiente al final de la transcripcion y no el modal", () => {
    useNexoStore.setState({
      activeConversationId: "a",
      messages: [user("u1"), assistant("a1", { status: "awaiting_approval", turnId: "t1" })],
      pendingApproval: { type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "git commit" },
    });
    render(<ChatStream />);
    const log = screen.getByRole("log");
    expect(within(log).getByRole("region", { name: "Nexo quiere ejecutar una acción" })).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Nexo necesita tu aprobación: git commit");
  });

  it("no pinta tarjeta en linea para aprobaciones cloud (van al modal)", () => {
    useNexoStore.setState({
      activeConversationId: "a",
      messages: [user("u1")],
      pendingApproval: { type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "provider_egress", confirm_strict: false, summary: "x" },
    });
    render(<ChatStream />);
    expect(screen.queryByRole("region", { name: /Nexo quiere/u })).toBeNull();
  });
});

describe("ChatStreamView", () => {
  it("es un log sin region viva por token y con estado vacio de bienvenida", () => {
    render(<ChatStreamView messages={[]} />);
    const log = screen.getByRole("log", { name: "Conversación con Nexo" });
    expect(log.getAttribute("aria-live")).toBe("off");
    expect(log.getAttribute("tabindex")).toBe("0");
    expect(screen.getByText("Nexo Desktop")).toBeTruthy();
  });

  it("muestra el estado vacio especifico de mision cuando emptyMode es mission", () => {
    render(<ChatStreamView messages={[]} emptyMode="mission" />);
    expect(screen.getByText("Todavía no hay mensajes de esta misión")).toBeTruthy();
    expect(screen.queryByText("Nexo Desktop")).toBeNull();
  });

  it("limita la columna a 700 px mediante la clase de la columna", () => {
    const { container } = render(<ChatStreamView messages={[user("u1")]} />);
    expect(container.querySelector(".chat-v1 .cv-col")).toBeTruthy();
  });

  it("anuncia solo inicio y fin del turno, no cada token", () => {
    const t = (key: string, options?: Record<string, unknown>) => `${key}${options ? JSON.stringify(options) : ""}`;
    const streaming = assistant("a1", { streaming: true, status: null, finalText: null, draftText: "a" });
    expect(announcementFor([user("u1"), streaming], null, t)).toBe("announce.working");
    // Mas tokens: el texto anunciado no cambia, asi que el lector no repite nada.
    expect(announcementFor([user("u1"), { ...streaming, draftText: "abcdef" }], null, t)).toBe("announce.working");
    expect(announcementFor([user("u1"), assistant("a1")], null, t)).toBe("announce.done");
    expect(announcementFor([assistant("a1", { status: "error" })], null, t)).toBe("announce.failed");
    expect(announcementFor([assistant("a1", { abandoned: true, status: "cancelled" })], null, t)).toBe("announce.cancelled");
    expect(announcementFor([{ kind: "error", id: "e", text: "x", createdAt: 1 }], null, t)).toBe("announce.error");
    expect(announcementFor([assistant("history-assistant-1")], null, t)).toBe("");
    expect(announcementFor([], null, t)).toBe("");
  });

  it("la region de estado muestra el anuncio recibido", () => {
    render(<ChatStreamView messages={[user("u1")]} announcement="Nexo terminó el turno" />);
    expect(screen.getByRole("status").textContent).toBe("Nexo terminó el turno");
  });

  it("un token nuevo no re-renderiza los mensajes anteriores", () => {
    const first = assistant("a1");
    const second = assistant("a2", { streaming: true, status: null, finalText: null, draftText: "hola" });
    const u1 = user("u1");
    const { rerender } = render(<ChatStreamView messages={[u1, first, user("u2"), second]} conversationId="c" />);
    const before = markdownRenders.count;
    expect(before).toBeGreaterThan(0);
    const messages: ChatMessage[] = [u1, first, user("u2"), second];
    // Se reutilizan las MISMAS referencias salvo el mensaje en curso, como hace el store.
    const userTwo = messages[2];
    for (let i = 1; i <= 20; i++) {
      rerender(<ChatStreamView messages={[u1, first, userTwo as UserMessage, { ...second, draftText: `hola ${"x".repeat(i)}` }]} conversationId="c" />);
    }
    expect(markdownRenders.count).toBe(before);
    expect(screen.getByText(/hola x{20}/u)).toBeTruthy();
  });

  describe("auto-scroll", () => {
    const tokens = (n: number) => assistant("live", { streaming: true, status: null, finalText: null, draftText: "x".repeat(n) });

    it("se pega al fondo mientras el usuario esta abajo", () => {
      const { rerender } = render(<ChatStreamView messages={[user("u1"), tokens(1)]} />);
      const log = screen.getByRole("log");
      expect(log.scrollTop).toBe(scrollHeight);
      scrollHeight = 2600;
      rerender(<ChatStreamView messages={[user("u1"), tokens(50)]} />);
      expect(log.scrollTop).toBe(2600);
      expect(screen.queryByRole("button", { name: "Ir al final" })).toBeNull();
    });

    it("si el usuario subio a leer no lo arrastra y ofrece Ir al final", () => {
      const { rerender } = render(<ChatStreamView messages={[user("u1"), tokens(1)]} />);
      const log = screen.getByRole("log");
      log.scrollTop = 100;
      fireEvent.scroll(log);
      const toEnd = screen.getByRole("button", { name: "Ir al final" });
      scrollHeight = 3200;
      rerender(<ChatStreamView messages={[user("u1"), tokens(80)]} />);
      expect(log.scrollTop).toBe(100);
      log.scrollTo = ((options: ScrollToOptions) => { log.scrollTop = options.top ?? 0; }) as unknown as typeof log.scrollTo;
      fireEvent.click(toEnd);
      expect(log.scrollTop).toBe(3200);
      expect(screen.queryByRole("button", { name: "Ir al final" })).toBeNull();
      // De nuevo pegado: el siguiente token vuelve a seguir el fondo.
      scrollHeight = 3400;
      rerender(<ChatStreamView messages={[user("u1"), tokens(120)]} />);
      expect(log.scrollTop).toBe(3400);
    });

    it("enviar un mensaje propio vuelve a enganchar el scroll", () => {
      const { rerender } = render(<ChatStreamView messages={[user("u1"), assistant("a1")]} />);
      const log = screen.getByRole("log");
      log.scrollTop = 0;
      fireEvent.scroll(log);
      scrollHeight = 2400;
      rerender(<ChatStreamView messages={[user("u1"), assistant("a1"), user("u2")]} />);
      expect(log.scrollTop).toBe(2400);
    });
  });

  describe("virtualizacion", () => {
    const many = (pairs: number): ChatMessage[] => Array.from({ length: pairs }, (_, i) => [user(`u${i}`), assistant(`a${i}`)]).flat();

    function mockViewport(): void {
      vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(clientHeight);
      vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(700);
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 0, y: 0, top: 0, left: 0, right: 700, bottom: 90, width: 700, height: 90, toJSON: () => ({}) });
    }

    it("no virtualiza por debajo de 60 elementos", () => {
      render(<ChatStreamView messages={many(20)} />);
      expect(screen.getAllByTestId("md")).toHaveLength(20);
    });

    it("por encima del umbral solo monta los elementos visibles", () => {
      mockViewport();
      render(<ChatStreamView messages={many(200)} />);
      const mounted = screen.getAllByTestId("md").length;
      expect(mounted).toBeGreaterThan(0);
      expect(mounted).toBeLessThan(40);
      expect(document.querySelector(".cv-virtual-space")).toBeTruthy();
    });

    it("respeta virtualizeThreshold personalizado", () => {
      mockViewport();
      render(<ChatStreamView messages={many(10)} virtualizeThreshold={5} />);
      expect(document.querySelector(".cv-virtual-space")).toBeTruthy();
    });

    it("la aprobacion en linea sigue accesible como ultimo elemento de una transcripcion virtualizada", () => {
      mockViewport();
      render(<ChatStreamView messages={many(100)} tail={<div role="region" aria-label="cola">tarjeta</div>} />);
      expect(screen.queryByText("tarjeta")).toBeNull();
      const log = screen.getByRole("log");
      act(() => {
        log.scrollTop = 1_000_000;
        fireEvent.scroll(log);
      });
      expect(screen.getByText("tarjeta")).toBeTruthy();
    });
  });
});
