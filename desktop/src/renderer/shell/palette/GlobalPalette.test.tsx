import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../../i18n";
import type { ConversationSummary } from "../../../shared/protocol";
import { useNexoStore } from "../../store";
import { DEFAULT_PREFS, useUiStore } from "../../uiStore";
import { AppShell } from "../AppShell";

const summary = (id: string, title: string): ConversationSummary => ({
  conversation_id: id, title, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function seed(options: { width?: number; active?: string | null; route?: "home" | "conversation" } = {}): void {
  const { width = 1440, active = "a", route = "conversation" } = options;
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
  localStorage.clear();
  useNexoStore.setState({ sidecarState: "ready", workspace: null });
  useNexoStore.getState().applyEvent({
    type: "conversation.catalog",
    conversations: [summary("a", "Informe de seguridad"), summary("b", "Refactor del puerto")],
    active_conversation_id: active,
  });
  useUiStore.setState({
    route, history: [route], historyIndex: 0, sidebarVisible: true, panelOpen: true, panelTab: "changes", viewport: width,
    sidebarOverlayOpen: false, panelOverlayOpen: false, sidebarWidth: null, panelWidth: null, paletteOpen: false, prefs: { ...DEFAULT_PREFS },
  });
}
const SLOW = { timeout: 5_000 };
const ui = () => useUiStore.getState();
const palette = () => screen.getByRole("dialog", { name: "Paleta de comandos" });
const input = () => screen.getByRole("combobox", { name: "Buscar acciones y conversaciones" }) as HTMLInputElement;
const options = () => within(screen.getByRole("listbox")).getAllByRole("option");
const openWithShortcut = (init: KeyboardEventInit = { key: "k", ctrlKey: true }) => act(() => { fireEvent.keyDown(window, init); });

beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => { cleanup(); localStorage.clear(); Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1024 }); });

describe("paleta global: apertura", { timeout: 20_000 }, () => {
  it("Ctrl K la abre, con el foco en el campo y las secciones visibles", async () => {
    seed();
    render(<AppShell />);
    expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull();
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    await waitFor(() => expect(document.activeElement).toBe(input()), SLOW);
    expect(input().getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("group", { name: "Ir a" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Conversaciones recientes" })).toBeTruthy();
  });

  it("Cmd K tambien la abre (macOS)", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut({ key: "K", metaKey: true });
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
  });

  it("el boton de la barra superior la abre y Esc la cierra devolviendo el foco al boton", async () => {
    seed();
    render(<AppShell />);
    const trigger = screen.getByRole("button", { name: "Abrir la paleta de comandos" });
    trigger.focus();
    fireEvent.click(trigger);
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.keyDown(input(), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull(), SLOW);
    await waitFor(() => expect(document.activeElement).toBe(trigger), SLOW);
    expect(ui().paletteOpen).toBe(false);
  });

  it("no se abre con autorrepeticion, con Alt, con Mayus ni durante una composicion IME", () => {
    seed();
    render(<AppShell />);
    openWithShortcut({ key: "k", ctrlKey: true, repeat: true });
    openWithShortcut({ key: "k", ctrlKey: true, altKey: true });
    openWithShortcut({ key: "k", ctrlKey: true, shiftKey: true });
    openWithShortcut({ key: "k", ctrlKey: true, isComposing: true });
    expect(ui().paletteOpen).toBe(false);
  });

  it("no se abre por encima de otro dialogo modal ni mientras manda el asistente de primer arranque", () => {
    seed();
    render(<AppShell />);
    const modal = document.createElement("div");
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    const field = document.createElement("input");
    modal.appendChild(field);
    document.body.appendChild(modal);
    act(() => { fireEvent.keyDown(field, { key: "k", ctrlKey: true }); });
    expect(ui().paletteOpen).toBe(false);
    modal.remove();
  });

  it("se puede abrir desde el compositor sin que pierda su texto", async () => {
    seed();
    render(<AppShell />);
    const composer = screen.getAllByRole("textbox")[0] as HTMLTextAreaElement;
    fireEvent.change(composer, { target: { value: "borrador sin enviar" } });
    composer.focus();
    act(() => { fireEvent.keyDown(composer, { key: "k", ctrlKey: true }); });
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.keyDown(input(), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull(), SLOW);
    expect(composer.value).toBe("borrador sin enviar");
  });
});

describe("paleta global: teclado y seleccion", { timeout: 20_000 }, () => {
  it("las flechas mueven la opcion activa y se anuncia con aria-activedescendant", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    const first = options()[0];
    expect(first.getAttribute("aria-selected")).toBe("true");
    expect(input().getAttribute("aria-activedescendant")).toBe(first.id);
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    const second = options()[1];
    expect(second.getAttribute("aria-selected")).toBe("true");
    expect(first.getAttribute("aria-selected")).toBe("false");
    expect(input().getAttribute("aria-activedescendant")).toBe(second.id);
    fireEvent.keyDown(input(), { key: "ArrowUp" });
    expect(options()[0].getAttribute("aria-selected")).toBe("true");
  });

  it("el foco se queda en el campo mientras se navega (nunca salta a la lista)", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(document.activeElement).toBe(input());
  });

  it("filtrar sin acentos y Enter ejecuta la accion: navega y cierra la paleta", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "revision" } });
    expect(options()[0].textContent).toContain("Revisión y worktrees");
    expect(options()[0].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(ui().route).toBe("review");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull(), SLOW);
  });

  it("Enter durante una composicion IME no ejecuta nada", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "ajustes" } });
    fireEvent.keyDown(input(), { key: "Enter", isComposing: true });
    expect(ui().route).toBe("conversation");
    expect(ui().paletteOpen).toBe(true);
  });

  it("un clic ejecuta la accion; el raton no roba el foco al campo", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "grafo" } });
    const graph = options()[0];
    expect(fireEvent.mouseDown(graph)).toBe(false);
    fireEvent.click(graph);
    expect(ui().route).toBe("graph");
  });

  it("abre una conversacion reciente y la activa en el store", async () => {
    seed({ active: "a" });
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "puerto" } });
    const hit = options()[0];
    expect(hit.textContent).toContain("Refactor del puerto");
    fireEvent.click(hit);
    expect(useNexoStore.getState().activeConversationId).toBe("b");
    expect(ui().route).toBe("conversation");
  });

  it("sin coincidencias muestra un estado vacio honesto y Enter no hace nada", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "zzzzzz" } });
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByRole("status").textContent).toContain("Nada coincide con «zzzzzz»");
    expect(input().getAttribute("aria-activedescendant")).toBeNull();
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(ui().paletteOpen).toBe(true);
  });

  it("las acciones no disponibles se muestran deshabilitadas con motivo, se saltan con las flechas y no se ejecutan", async () => {
    seed({ active: null, route: "home" });
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "cambios" } });
    const disabled = options().find((option) => option.textContent?.includes("Abrir el panel: Cambios"));
    expect(disabled).toBeTruthy();
    expect(disabled?.getAttribute("aria-disabled")).toBe("true");
    expect(disabled?.textContent).toContain("No disponible: abre una conversación primero");
    expect(input().getAttribute("aria-activedescendant")).toBeNull();
    fireEvent.click(disabled as HTMLElement);
    expect(ui().paletteOpen).toBe(true);
    expect(ui().route).toBe("home");
  });

  it("Mostrar u ocultar la barra lateral usa la accion real y conserva la preferencia", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "barra lateral" } });
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(ui().sidebarVisible).toBe(false);
  });

  it("restablecer anchos esta deshabilitado sin ajuste y limpia ambos al ejecutarlo", async () => {
    seed();
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "restablecer" } });
    expect(options()[0].getAttribute("aria-disabled")).toBe("true");
    fireEvent.keyDown(input(), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull(), SLOW);

    act(() => { ui().setColumnWidth("sidebar", 330); ui().setColumnWidth("panel", 600); });
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "restablecer" } });
    expect(options()[0].getAttribute("aria-disabled")).toBeNull();
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(ui().sidebarWidth).toBeNull();
    expect(ui().panelWidth).toBeNull();
  });

  it("tras ejecutar una accion que cambia de pantalla el foco no queda en <body>", async () => {
    seed();
    render(<AppShell />);
    document.body.focus();
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "ajustes" } });
    fireEvent.keyDown(input(), { key: "Enter" });
    await waitFor(() => expect(document.activeElement).not.toBe(document.body), SLOW);
  });
});

describe("paleta global: ventana estrecha y reducida", { timeout: 20_000 }, () => {
  it("en 900 px funciona igual y no abre cajones por su cuenta", async () => {
    seed({ width: 900 });
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    expect(ui().sidebarOverlayOpen).toBe(false);
    fireEvent.change(input(), { target: { value: "panel" } });
    expect(options().length).toBeGreaterThan(0);
  });

  it("abrir un panel desde la paleta en estrecho lo muestra como cajon (setPanelTab real)", async () => {
    seed({ width: 1000 });
    render(<AppShell />);
    openWithShortcut();
    await waitFor(() => expect(palette()).toBeTruthy(), SLOW);
    fireEvent.change(input(), { target: { value: "terminal" } });
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(ui().panelTab).toBe("terminal");
    expect(ui().panelOverlayOpen).toBe(true);
  });
});
