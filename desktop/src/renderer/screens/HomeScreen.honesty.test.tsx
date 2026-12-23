// A12/A17: Inicio describe acciones y atajos que su flujo real puede ejecutar.
import { act, cleanup, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage, type Language } from "../i18n";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { HomeScreen } from "./HomeScreen";
import { useComposerBus } from "../components/composerBus";

const copy = {
  es: {
    fix: "Arreglar los tests que fallan",
    fixHint: "Crea una conversación ordinaria con este encargo; no inicia una misión autónoma ni un worktree aislado.",
    fixPrompt: "Ejecuta los tests, localiza los que fallan y propón cómo arreglarlos.",
    label: "Mensaje para Nexo",
    keyboardHint: "Enter para enviar · Mayús Enter para una nueva línea",
    capabilitiesHint: "/ comandos · @ archivos",
  },
  en: {
    fix: "Fix the failing tests",
    fixHint: "Creates an ordinary conversation with this request; it does not start an autonomous mission or an isolated worktree.",
    fixPrompt: "Run the tests, find the failing ones and propose how to fix them.",
    label: "Message for Nexo",
    keyboardHint: "Enter to send · Shift Enter for a new line",
    capabilitiesHint: "/ commands · @ files",
  },
} satisfies Record<Language, Record<string, string>>;

describe("Inicio: acciones y ayuda honestas", () => {
  const createConversation = vi.fn();
  const sendChat = vi.fn();

  beforeEach(() => {
    createConversation.mockReset();
    sendChat.mockReset();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { createConversation, sendChat };
    useComposerBus.setState({ drafts: {}, request: null });
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {} });
    useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0, projectFilter: null, pendingPrompt: null });
  });

  afterEach(() => {
    cleanup();
    delete (window as unknown as { nexo?: unknown }).nexo;
    setLanguage("es");
  });

  it.each<Language>(["es", "en"])("A12: explica la creación ordinaria y el límite de aislamiento (%s)", (language) => {
    act(() => setLanguage(language));
    render(<HomeScreen />);
    const text = copy[language];
    const action = screen.getByRole("button", { name: `${text.fix} ${text.fixHint}` });
    expect(screen.getByText(text.fixHint)).toBeTruthy();

    fireEvent.click(action);
    expect(createConversation).toHaveBeenCalledTimes(1);
    expect(createConversation).toHaveBeenCalledWith();
    expect(useUiStore.getState().pendingPrompt?.text).toBe(text.fixPrompt);
    expect(useUiStore.getState().route).toBe("conversation");
  });

  it.each<Language>(["es", "en"])("A17: anuncia solo atajos reales y los asocia al campo (%s)", (language) => {
    act(() => setLanguage(language));
    const apply = useNexoStore.getState().applyEvent;
    apply({ type: "conversation.catalog", active_conversation_id: "draft", conversations: [{
      conversation_id: "draft", title: "Draft", project_id: null, primary_working_directory: null,
      permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto",
      runtime_status: "idle", queued_position: null, created_at: "", updated_at: "", archived_at: null,
    }] });
    apply({ type: "conversation.history", conversation_id: "draft", messages: [] });
    render(<HomeScreen />);
    const text = copy[language];
    const input = screen.getByRole("textbox", { name: text.label });
    const hint = screen.getByText(text.keyboardHint);
    expect(input.getAttribute("aria-describedby")).toBe(hint.id);
    expect(hint.id).not.toBe("");
    expect(screen.getByText(text.capabilitiesHint)).toBeTruthy();

    fireEvent.change(input, { target: { value: "Primera línea" } });
    const newline = createEvent.keyDown(input, { key: "Enter", shiftKey: true });
    fireEvent(input, newline);
    expect(newline.defaultPrevented).toBe(false);
    expect(createConversation).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "Primera línea\nSegunda línea" } });
    const submit = createEvent.keyDown(input, { key: "Enter" });
    fireEvent(input, submit);
    expect(submit.defaultPrevented).toBe(true);
    expect(createConversation).not.toHaveBeenCalled();
    expect(sendChat).toHaveBeenCalledWith("draft", "Primera línea\nSegunda línea", []);
    expect(useUiStore.getState().route).toBe("conversation");
  });
});
