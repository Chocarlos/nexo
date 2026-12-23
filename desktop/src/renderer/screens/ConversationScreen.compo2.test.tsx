// Ronda de pulido del compositor: h1 de la conversacion, patron combobox ARIA valido,
// ayuda por ancho del compositor, relleno de la barra de Inicio y modelo pendiente.
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { setLanguage } from "../i18n";
import { ComposerView, type ComposerViewProps } from "../components/Composer";
import { useComposerBus } from "../components/composerBus";
import { useMissionStore } from "../mission/missionModel";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { ConversationScreen } from "./ConversationScreen";
import { HomeScreen } from "./HomeScreen";

const composerCss = readFileSync(resolve(process.cwd(), "src/renderer/components/composer.css"), "utf8");

function seed(): void {
  const apply = useNexoStore.getState().applyEvent;
  apply({
    type: "conversation.catalog", active_conversation_id: "a",
    conversations: [{
      conversation_id: "a", title: "Auditar el runtime", project_id: null, primary_working_directory: null, permission_mode: "ask",
      reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
      created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
    }],
  });
  apply({ type: "conversation.history", conversation_id: "a", messages: [] });
  apply({
    type: "commands.catalog", conversation_id: "a",
    commands: [{ name: "/status", description: "Estado local", usage: "/status", arguments: [], keywords: [], available: true }],
  });
  useUiStore.setState({
    route: "conversation", history: ["conversation"], historyIndex: 0, panelOpen: false, panelTab: "plan",
    prefs: { ...DEFAULT_PREFS },
  });
}

beforeEach(() => {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, commands: [] });
  useMissionStore.setState({ byConversation: {} });
  useComposerBus.setState({ request: null });
  useUiStore.setState({ viewport: 1440, sidebarOverlayOpen: false, panelOverlayOpen: false });
});
afterEach(() => {
  cleanup();
  setLanguage("es");
});

const field = () => screen.getByRole("textbox", { name: "Mensaje para Nexo" }) as HTMLTextAreaElement;

async function violations(rules: string[]): Promise<string[]> {
  // Dentro de act: los efectos del compositor que se resuelven mientras axe recorre el DOM no avisan.
  let result!: axe.AxeResults;
  await act(async () => { result = await axe.run(document.body, { runOnly: { type: "rule", values: rules } }); });
  return result.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.html.slice(0, 80)).join(" | ")}`);
}

describe("Punto 2: h1 y patron ARIA del campo", () => {
  it("la conversacion tiene un h1 con el titulo de la conversacion", () => {
    seed();
    render(<ConversationScreen />);
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings.some((heading) => heading.textContent === "Auditar el runtime")).toBe(true);
  });

  it("axe no encuentra aria-allowed-role ni page-has-heading-one con una conversacion con mensajes", async () => {
    seed();
    useNexoStore.getState().applyEvent({
      type: "conversation.history", conversation_id: "a",
      messages: [{ id: "m1", role: "user", content: "hola", created_at: "2026-01-01" }],
    } as never);
    render(<ConversationScreen />);
    expect(await violations(["aria-allowed-role", "page-has-heading-one", "aria-allowed-attr", "aria-valid-attr-value", "aria-required-attr", "aria-input-field-name"])).toEqual([]);
  });

  it("con la conversacion vacia hay exactamente un h1 (el titulo) y la bienvenida de ChatStream es h2", async () => {
    seed();
    render(<ConversationScreen />);
    const h1 = screen.getAllByRole("heading", { level: 1 });
    expect(h1.map((heading) => heading.textContent)).toEqual(["Auditar el runtime"]);
    expect(screen.getByRole("heading", { level: 2, name: "Nexo Desktop" })).toBeTruthy();
    expect(await violations(["page-has-heading-one", "heading-order"])).toEqual([]);
  });

  it("textbox con autocompletado ARIA 1.2: sin combobox, menu operable con flechas/Enter/Esc y anunciado", async () => {
    seed();
    useNexoStore.getState().applyEvent({
      type: "commands.catalog", conversation_id: "a",
      commands: ["status", "help", "model"].map((name) => ({ name: `/${name}`, description: name, usage: `/${name}`, arguments: [], keywords: [], available: true })),
    });
    render(<ConversationScreen />);
    const input = field();
    expect(input.tagName).toBe("TEXTAREA");
    expect(input.hasAttribute("role")).toBe(false);
    expect(input.hasAttribute("aria-expanded")).toBe(false);
    // Ni en el textarea ni en un contenedor: el patron 1.1 (div role=combobox) esta retirado.
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(input.getAttribute("aria-autocomplete")).toBe("list");
    expect(input.hasAttribute("aria-controls")).toBe(false);
    const status = document.querySelector(".cmp-root [role=status]") as HTMLElement;
    expect(status.textContent).toBe("");

    input.focus();
    fireEvent.change(input, { target: { value: "/" } });
    const listbox = screen.getByRole("listbox");
    expect(input.getAttribute("aria-controls")).toBe(listbox.id);
    const first = input.getAttribute("aria-activedescendant") ?? "";
    expect(document.getElementById(first)?.getAttribute("aria-selected")).toBe("true");
    expect(status.textContent).toBe("3 comandos disponibles. Flechas para elegir, Enter para insertar, Esc para cerrar.");
    expect(await violations(["aria-allowed-role", "aria-allowed-attr", "aria-valid-attr-value", "aria-required-attr", "aria-required-children", "aria-required-parent"])).toEqual([]);

    fireEvent.keyDown(input, { key: "ArrowDown" });
    const second = input.getAttribute("aria-activedescendant") ?? "";
    expect(second).not.toBe(first);
    expect(document.getElementById(second)?.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(input);

    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(input.hasAttribute("aria-controls")).toBe(false);
    expect(input.hasAttribute("aria-activedescendant")).toBe(false);
    expect(status.textContent).toBe("");

    fireEvent.change(input, { target: { value: "/he" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input.value).toBe("/help");
  });
});

describe("Punto 4: placeholder de Inicio", () => {
  it.each([["es", "Pide un cambio o haz una pregunta…"], ["en", "Ask for a change or ask a question…"]] as const)("no insinua una mision (%s)", (language, expected) => {
    seed();
    seed();
    setLanguage(language);
    useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0, projectFilter: null, pendingPrompt: null });
    render(<HomeScreen />);
    const placeholder = (document.getElementById("prompt-home") as HTMLTextAreaElement).placeholder;
    expect(placeholder).toBe(expected);
    expect(placeholder).not.toMatch(/misi[oó]n|mission/i);
  });
});

describe("Puntos 5 y 6: reglas de CSS del compositor", () => {
  it("la ayuda se decide por el hueco real de la fila, sin umbrales de viewport ni de contenedor", () => {
    expect(composerCss).not.toMatch(/@media[^{]*(min|max)-width[^{]*\{[^}]*cmp-hint/);
    // Ningun @container con numero magico decide la ayuda del compositor de conversacion.
    expect(composerCss).not.toMatch(/@container[^{]*\{\s*\.cmp-root \.cmp-hint/);
    expect(composerCss).not.toMatch(/\.cmp-root \.cmp-hint\s*\{\s*display:\s*none/);
    // Hueco propio: toma solo el sobrante, sin ancho intrinseco, recortado a una linea.
    const rule = composerCss.match(/\.cmp-root \.cmp-hint\s*\{([^}]*)\}/)?.[1] ?? "";
    expect(rule).toMatch(/flex:\s*1 1 0/);
    expect(rule).toMatch(/min-width:\s*0/);
    expect(rule).toMatch(/contain:\s*inline-size/);
    expect(rule).toMatch(/flex-wrap:\s*wrap/);
    expect(rule).toMatch(/overflow:\s*hidden/);
    expect(composerCss).toMatch(/\.cmp-root \.cmp-hint::before\s*\{[^}]*width:\s*0/);
  });

  it("la ayuda es un hueco propio de la barra, justo antes del grupo modelo + Enviar y fuera de el", () => {
    seed();
    render(<ConversationScreen />);
    const actions = screen.getByRole("group", { name: "Modelo y envío" });
    const slot = screen.getByText("/ comandos · @ archivos").parentElement as HTMLElement;
    expect(slot.className).toContain("cmp-hint");
    expect(actions.contains(slot)).toBe(false);
    expect(slot.nextElementSibling).toBe(actions);
  });

  it("el relleno de la barra solo se aplica dentro de .cmp-root (Inicio conserva 6px 10px 10px)", () => {
    expect(composerCss).toMatch(/\.cmp-root \.cmp-bar\s*\{[^}]*padding:\s*4px 8px 8px/);
    expect(composerCss).not.toMatch(/(^|\n)\.cmp \.cmp-bar\s*\{/);
  });
});

describe("Punto 7: modelo o esfuerzo pendiente de confirmacion", () => {
  const baseProps: ComposerViewProps = {
    busy: false, turnInFlight: false, attachments: [], commands: [], effort: "medium", modelId: "auto", models: [],
    onSend: vi.fn(), onCancel: vi.fn(), onPickAttachments: vi.fn(), onRemoveAttachment: vi.fn(), onEffortChange: vi.fn(), onModelChange: vi.fn(),
  };

  it("sin cambio pedido el chip no avisa", () => {
    render(<ComposerView {...baseProps} />);
    expect(screen.getByRole("button", { name: "Modelo y esfuerzo: Auto · Medio" })).toBeTruthy();
    expect(screen.queryByText(/pendiente/)).toBeNull();
  });

  it("con pendingChange el chip lo indica en texto y en su nombre accesible", () => {
    render(<ComposerView {...baseProps} pendingChange />);
    const chip = screen.getByRole("button", { name: /cambio pendiente de confirmación/ });
    expect(chip.textContent).toContain("pendiente");
  });

  it("con un nombre de modelo largo solo se recorta el nombre: «pendiente» no queda dentro del recorte", () => {
    render(<ComposerView {...baseProps} pendingChange />);
    const chip = screen.getByRole("button", { name: /cambio pendiente de confirmación/ });
    const name = chip.querySelector(".cmp-model-name");
    expect(name?.textContent).toBe("Auto");
    expect(name?.contains(chip.querySelector(".cmp-pending"))).toBe(false);
    expect(composerCss).toMatch(/\.cmp-model-chip \.cmp-model-name\s*\{[^}]*text-overflow:\s*ellipsis/);
    expect(composerCss).toMatch(/\.cmp-model-chip \.cmp-pending\s*\{\s*flex-shrink:\s*0/);
  });

  it.each([["pendingModelId", "other"], ["pendingEffort", "high"]] as const)("el compositor conectado al store lo muestra con %s y lo quita al confirmarse", (key, value) => {
    seed();
    useNexoStore.setState((state) => ({
      activeConversationId: "a",
      conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, [key]: value } },
    }));
    render(<ConversationScreen />);
    expect(screen.getByRole("button", { name: /cambio pendiente de confirmación/ })).toBeTruthy();
    cleanup();
    useNexoStore.setState((state) => ({
      conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, [key]: null } },
    }));
    render(<ConversationScreen />);
    expect(screen.queryByRole("button", { name: /cambio pendiente de confirmación/ })).toBeNull();
  });
});
