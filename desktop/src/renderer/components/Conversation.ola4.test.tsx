import "../i18n";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore, type AssistantMessage, type ChatMessage } from "../store";
import { ChatStream, ChatStreamView, retryTargetOf } from "./ChatStream";
import { CodeBlock, COLLAPSIBLE_LINES } from "./CodeBlock";
import { useComposerBus } from "./composerBus";
import { MessageBubble } from "./MessageBubble";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const assistant = (over: Partial<AssistantMessage> = {}): AssistantMessage => ({
  kind: "assistant", id: "a1", turnId: "t1", draftSeq: 0, draftText: "", finalText: null, status: null, streaming: false,
  abandoned: false, phase: null, createdAt: 1_700_000_000_000, phases: [], startedAt: 1_700_000_000_000, endedAt: null, ...over,
});
const user = (text: string, over: Record<string, unknown> = {}): ChatMessage => ({ kind: "user", id: `u-${text}`, text, createdAt: 1_700_000_000_000, ...over }) as ChatMessage;
const summary = (effort: ConversationSummary["reasoning_effort"]): ConversationSummary => ({
  conversation_id: "a", title: "a", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: effort,
  model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "t", updated_at: "t", archived_at: null,
});

describe("reintentar el ultimo turno", () => {
  it.each([
    ["error", { status: "error" as const }],
    ["cancelled", { status: "cancelled" as const }],
    ["abandoned", { abandoned: true }],
  ])("ofrece el reintento cuando el turno termina en %s", (_name, over) => {
    const onRetry = vi.fn();
    render(<MessageBubble message={assistant(over)} onRetry={onRetry} />);
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("no lo ofrece si el turno salio bien, esta en curso o no hay manejador", () => {
    const { rerender } = render(<MessageBubble message={assistant({ status: "ok", finalText: "listo" })} onRetry={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    rerender(<MessageBubble message={assistant({ streaming: true, status: "error" })} onRetry={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    rerender(<MessageBubble message={assistant({ status: "error" })} />);
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
  });

  it("retryTargetOf solo apunta al ultimo turno fallido con un texto reenviable", () => {
    const failed = assistant({ id: "a2", status: "error" });
    expect(retryTargetOf([user("hola"), failed])).toEqual({ id: "a2", text: "hola" });
    expect(retryTargetOf([user("hola"), failed, user("otra")])).toBeNull();
    expect(retryTargetOf([user("hola"), assistant({ status: "ok" })])).toBeNull();
    expect(retryTargetOf([user("hola"), assistant({ status: "error", streaming: true })])).toBeNull();
    expect(retryTargetOf([failed])).toBeNull();
    expect(retryTargetOf([user("   "), failed])).toBeNull();
    expect(retryTargetOf([user("hola", { rejected: true }), failed])).toBeNull();
    // Con adjuntos el reenvio no los reconstruye: no se ofrece.
    expect(retryTargetOf([user("mira", { attachment_refs: [{ attachment_id: "x" }] }), failed])).toBeNull();
  });

  it("la transcripcion reenvia el texto original y solo en el ultimo turno", () => {
    const onRetry = vi.fn();
    const messages = [user("primera"), assistant({ id: "a1", status: "error" }), user("segunda"), assistant({ id: "a2", status: "cancelled" })];
    render(<ChatStreamView messages={messages as never} onRetry={onRetry} />);
    const buttons = screen.getAllByRole("button", { name: "Reintentar" });
    expect(buttons).toHaveLength(1);
    fireEvent.click(buttons[0]);
    expect(onRetry).toHaveBeenCalledWith("segunda");
  });

  it("la transcripcion conectada no ofrece reintentar mientras hay un turno en curso", () => {
    useNexoStore.setState({ messages: [user("hola"), assistant({ status: "error" })], turnInFlight: false, sendPending: false } as never);
    const { unmount } = render(<ChatStream />);
    expect(screen.getByRole("button", { name: "Reintentar" })).toBeTruthy();
    unmount();
    useNexoStore.setState({ turnInFlight: true } as never);
    render(<ChatStream />);
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    useNexoStore.setState({ messages: [], turnInFlight: false } as never);
  });
});

describe("indicador de razonamiento", () => {
  beforeEach(() => {
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("high")] });
  });

  it("muestra el esfuerzo vigente mientras el turno esta en curso", () => {
    render(<MessageBubble message={assistant({ streaming: true })} />);
    expect(screen.getByText("Razonamiento: Alto")).toBeTruthy();
  });

  it("se oculta sin esfuerzo adicional y cuando el turno ya termino", () => {
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("none")] });
    const { rerender } = render(<MessageBubble message={assistant({ streaming: true })} />);
    expect(screen.queryByText(/Razonamiento:/)).toBeNull();
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("high")] });
    rerender(<MessageBubble message={assistant({ streaming: false, status: "ok", finalText: "ok" })} />);
    expect(screen.queryByText(/Razonamiento:/)).toBeNull();
  });
});

describe("acciones en bloques de codigo", () => {
  beforeEach(() => { useComposerBus.setState({ request: null }); });

  it("inserta el codigo cercado en el compositor sin enviarlo", () => {
    render(<CodeBlock lang="python" content={"print('hola')\n"} />);
    fireEvent.click(screen.getByRole("button", { name: "Insertar el código en el mensaje (sin enviarlo)" }));
    expect(useComposerBus.getState().request?.text).toBe("```python\nprint('hola')\n```");
  });

  it("los bloques cortos no ofrecen contraer", () => {
    render(<CodeBlock lang="ts" content={"const a = 1;"} />);
    expect(screen.queryByRole("button", { name: /Contraer/ })).toBeNull();
  });

  it("los bloques largos se contraen y expanden sin perder el contenido", () => {
    const content = Array.from({ length: COLLAPSIBLE_LINES + 6 }, (_, index) => `linea ${index}`).join("\n");
    const { container } = render(<CodeBlock lang="" content={content} />);
    const toggle = screen.getByRole("button", { name: `Contraer el bloque de ${COLLAPSIBLE_LINES + 6} líneas` });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(toggle);
    expect(container.querySelector("pre")?.className).toContain("is-collapsed");
    expect(container.querySelector("code")?.textContent).toBe(content);
    fireEvent.click(screen.getByRole("button", { name: `Expandir el bloque de ${COLLAPSIBLE_LINES + 6} líneas` }));
    expect(container.querySelector("pre")?.className).not.toContain("is-collapsed");
  });
});
