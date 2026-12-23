import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, selectPanelShown, selectSidebarShown, useUiStore } from "../uiStore";
import { AppShell } from "./AppShell";
import { TitleBar } from "./TitleBar";

const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: `Conv ${id}`, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function seed(width: number, route: "home" | "conversation" = "conversation"): void {
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
  useNexoStore.setState({ sidecarState: "ready", workspace: null });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a"), summary("b")], active_conversation_id: "a" });
  useUiStore.setState({
    route, history: [route], historyIndex: 0, sidebarVisible: true, panelOpen: true, panelTab: "changes",
    viewport: width, sidebarOverlayOpen: false, panelOverlayOpen: false, prefs: { ...DEFAULT_PREFS },
  });
  localStorage.clear();
}
const ui = () => useUiStore.getState();
// Margen para CI cargada (Windows, jsdom): react-aria abre menus y dialogos en varios ticks.
const SLOW = { timeout: 5_000 };

beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => { cleanup(); localStorage.clear(); Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1024 }); });

describe("estrecho frente a preferencia", { timeout: 20_000 }, () => {
  it("ancho: usa la preferencia guardada; estrecho: arranca cerrado aunque la preferencia sea abrir", () => {
    seed(1440);
    expect(selectSidebarShown(ui())).toBe(true);
    expect(selectPanelShown(ui())).toBe(true);
    seed(1000);
    expect(selectSidebarShown(ui())).toBe(true);
    expect(selectPanelShown(ui())).toBe(false);
    seed(800);
    expect(selectSidebarShown(ui())).toBe(false);
    expect(selectPanelShown(ui())).toBe(false);
  });

  it("abrir y cerrar en estrecho no toca la preferencia", () => {
    seed(800);
    ui().toggleSidebar();
    expect(ui().sidebarOverlayOpen).toBe(true);
    expect(ui().sidebarVisible).toBe(true);
    ui().setPanelTab("terminal");
    expect(ui()).toMatchObject({ panelOverlayOpen: true, sidebarOverlayOpen: false, panelOpen: true });
    ui().closeOverlays();
    expect(ui()).toMatchObject({ panelOverlayOpen: false, sidebarOverlayOpen: false });
    const saved = JSON.parse(localStorage.getItem("nexo.desktop.layout.v1") ?? "{}");
    expect(saved.sidebarVisible ?? true).toBe(true);
    expect(saved.panelOpen ?? true).toBe(true);
  });

  it("plegar en ancho es preferencia persistente; al estrechar y ensanchar se recupera tal cual", () => {
    seed(1440);
    ui().toggleSidebar();
    expect(ui().sidebarVisible).toBe(false);
    expect(JSON.parse(localStorage.getItem("nexo.desktop.layout.v1")!).sidebarVisible).toBe(false);
    ui().setViewport(800);
    ui().toggleSidebar();
    expect(ui().sidebarOverlayOpen).toBe(true);
    ui().setViewport(1440);
    expect(ui()).toMatchObject({ sidebarOverlayOpen: false, panelOverlayOpen: false, sidebarVisible: false });
  });

  it("elegir una conversacion en estrecho cierra la barra pero no cambia la preferencia", () => {
    seed(800, "home");
    render(<AppShell />);
    fireEvent.click(screen.getByRole("button", { name: "Mostrar la barra lateral de conversaciones" }));
    fireEvent.click(screen.getAllByRole("button", { name: /Conv b/ })[0]!);
    expect(ui().sidebarOverlayOpen).toBe(false);
    expect(ui().sidebarVisible).toBe(true);
    expect(screen.queryByRole("complementary", { name: "Conversaciones" })).toBeNull();
    act(() => ui().setViewport(1440));
    expect(selectSidebarShown(ui())).toBe(true);
  });
});

describe("superpuestos: fondo, clic fuera, Esc y foco", { timeout: 20_000 }, () => {
  it("la barra superpuesta muestra fondo; clic fuera la cierra", () => {
    seed(800, "home");
    render(<AppShell />);
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Mostrar la barra lateral de conversaciones" }));
    expect(screen.getByRole("complementary", { name: "Conversaciones" })).toBeTruthy();
    fireEvent.click(screen.getByTestId("shell-scrim"));
    expect(screen.queryByRole("complementary", { name: "Conversaciones" })).toBeNull();
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
  });

  it("Esc cierra el panel superpuesto y el foco vuelve al boton que lo abrio", async () => {
    seed(1000);
    render(<AppShell />);
    expect(screen.queryByRole("complementary", { name: "Cambios" })).toBeNull();
    const tab = screen.getByRole("button", { name: "Cambios" });
    tab.focus();
    fireEvent.click(tab);
    expect(screen.getByRole("complementary", { name: "Cambios" })).toBeTruthy();
    expect(screen.getByTestId("shell-scrim")).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "Cambios" })).toBeNull(), SLOW);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cambios" }));
    expect(ui().panelOpen).toBe(true);
  });

  it("Esc devuelve el foco al boton de la barra lateral", () => {
    seed(800, "home");
    render(<AppShell />);
    const button = screen.getByRole("button", { name: "Mostrar la barra lateral de conversaciones" });
    button.focus();
    fireEvent.click(button);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it("Esc dentro de un menu o dialogo abierto no cierra el panel", () => {
    seed(1000);
    render(<AppShell />);
    fireEvent.click(screen.getByRole("button", { name: "Cambios" }));
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.appendChild(dialog);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(ui().panelOverlayOpen).toBe(true);
    dialog.remove();
  });

  it("Esc con un modal abierto (aria-modal) es del modal aunque el foco este fuera", () => {
    seed(1000);
    render(<AppShell />);
    fireEvent.click(screen.getByRole("button", { name: "Cambios" }));
    const modal = document.createElement("div");
    modal.setAttribute("aria-modal", "true");
    document.body.appendChild(modal);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(ui().panelOverlayOpen).toBe(true);
    modal.remove();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(ui().panelOverlayOpen).toBe(false);
  });

  it("Esc en un menu real (react-aria) cierra el menu, no el panel superpuesto", async () => {
    seed(1000);
    render(<AppShell />);
    fireEvent.click(screen.getByRole("button", { name: "Cambios" }));
    const trigger = screen.getByRole("button", { name: /Opciones de la conversación: Conv a/ });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.keyUp(trigger, { key: "ArrowDown" });
    const menu = await screen.findByRole("menu", {}, SLOW);
    fireEvent.keyDown(document.activeElement ?? menu, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull(), SLOW);
    expect(ui().panelOverlayOpen).toBe(true);
  });

  it("Esc en la busqueda de la barra superpuesta cierra solo la busqueda", () => {
    seed(800, "home");
    useUiStore.setState({ searchOpen: true });
    render(<AppShell />);
    fireEvent.click(screen.getByRole("button", { name: "Mostrar la barra lateral de conversaciones" }));
    const search = screen.getByRole("searchbox");
    fireEvent.keyDown(search, { key: "Escape" });
    expect(ui().searchOpen).toBe(false);
    expect(ui().sidebarOverlayOpen).toBe(true);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(ui().sidebarOverlayOpen).toBe(false);
  });

  it("redimensionar en caliente: los superpuestos se cierran al cruzar el umbral y la preferencia se respeta", () => {
    seed(1440);
    render(<AppShell />);
    const resize = (width: number) => act(() => {
      Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
      window.dispatchEvent(new Event("resize"));
    });
    expect(screen.getByRole("complementary", { name: "Conversaciones" })).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "Cambios" })).toBeTruthy();
    resize(800);
    expect(ui().viewport).toBe(800);
    expect(screen.queryByRole("complementary", { name: "Conversaciones" })).toBeNull();
    expect(screen.queryByRole("complementary", { name: "Cambios" })).toBeNull();
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Mostrar la barra lateral de conversaciones" }));
    expect(screen.getByTestId("shell-scrim")).toBeTruthy();
    resize(850); // mismo modo: sigue abierta
    expect(ui().sidebarOverlayOpen).toBe(true);
    resize(1000); // cruza el umbral de la barra: se cierra el transitorio y vuelve la preferencia
    expect(ui().sidebarOverlayOpen).toBe(false);
    expect(screen.getByRole("complementary", { name: "Conversaciones" })).toBeTruthy();
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
    resize(1440);
    expect(screen.getByRole("complementary", { name: "Cambios" })).toBeTruthy();
    expect(localStorage.getItem("nexo.desktop.layout.v1")).toBeNull();
  });

  it("en ancho no hay fondo ni Esc que cierre la barra", () => {
    seed(1440);
    render(<AppShell />);
    expect(screen.queryByTestId("shell-scrim")).toBeNull();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(ui().sidebarVisible).toBe(true);
  });
});

describe("barra de titulo estrecha", { timeout: 20_000 }, () => {
  it("con ancho suficiente muestra las pestañas; en estrecho las pliega en un menu", async () => {
    seed(1440);
    const { unmount } = render(<TitleBar />);
    expect(screen.getByRole("group", { name: "Panel lateral" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Paneles" })).toBeNull();
    unmount();

    seed(500);
    render(<TitleBar />);
    expect(screen.queryByRole("group", { name: "Panel lateral" })).toBeNull();
    const trigger = screen.getByRole("button", { name: "Paneles" });
    // Boton de menu: aria-haspopup/aria-expanded, sin aria-pressed (que choca con el menu).
    expect(trigger.getAttribute("aria-haspopup")).toBe("true");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(trigger.hasAttribute("aria-pressed")).toBe(false);
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.keyUp(trigger, { key: "ArrowDown" });
    const menu = await screen.findByRole("menu", {}, SLOW);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    const items = within(menu).getAllByRole("menuitemradio");
    expect(items).toHaveLength(5);
    // Con el panel cerrado (estrecho arranca cerrado) ninguna pestaña va marcada.
    expect(items.filter((item) => item.getAttribute("aria-checked") === "true")).toHaveLength(0);
    fireEvent.click(within(menu).getByRole("menuitemradio", { name: "Terminal" }));
    await waitFor(() => expect(ui()).toMatchObject({ panelTab: "terminal", panelOverlayOpen: true }), SLOW);
  });

  it("el menu plegado marca la pestaña abierta y elegirla otra vez cierra el panel", async () => {
    seed(500);
    act(() => ui().setPanelTab("terminal"));
    render(<TitleBar />);
    const trigger = screen.getByRole("button", { name: "Paneles" });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.keyUp(trigger, { key: "ArrowDown" });
    const menu = await screen.findByRole("menu", {}, SLOW);
    const terminal = within(menu).getByRole("menuitemradio", { name: "Terminal" });
    expect(terminal.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(terminal);
    await waitFor(() => expect(ui().panelOverlayOpen).toBe(false), SLOW);
    expect(ui().panelOpen).toBe(true);
  });

  it("siempre quedan visibles el titulo y la campana", () => {
    seed(390);
    render(<TitleBar />);
    expect(screen.getByRole("button", { name: /Opciones de la conversación: Conv a/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Notificaciones" })).toBeTruthy();
  });
});

describe("menu del titulo", { timeout: 20_000 }, () => {
  async function openTitleMenu(): Promise<HTMLElement> {
    const trigger = screen.getByRole("button", { name: /Opciones de la conversación: Conv a/ });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.keyUp(trigger, { key: "ArrowDown" });
    return screen.findByRole("menu", {}, SLOW);
  }

  it("ofrece renombrar y archivar; abrir carpeta solo con workspace", async () => {
    seed(1440);
    const { unmount } = render(<TitleBar />);
    const menu = await openTitleMenu();
    expect(within(menu).getByRole("menuitem", { name: "Renombrar" })).toBeTruthy();
    expect(within(menu).getByRole("menuitem", { name: "Archivar" })).toBeTruthy();
    expect(within(menu).queryByRole("menuitem", { name: /Abrir/ })).toBeNull();
    unmount();

    seed(1440);
    useNexoStore.setState({ workspace: "C:/proyectos/nexo" });
    render(<TitleBar />);
    expect(within(await openTitleMenu()).getAllByRole("menuitem")).toHaveLength(3);
  });

  it("Archivar usa la accion existente de la conversacion activa", async () => {
    seed(1440);
    const archiveConversation = vi.fn();
    useNexoStore.setState({ archiveConversation });
    render(<TitleBar />);
    fireEvent.click(within(await openTitleMenu()).getByRole("menuitem", { name: "Archivar" }));
    await waitFor(() => expect(archiveConversation).toHaveBeenCalledWith("a"), SLOW);
  });

  it("Renombrar abre el dialogo existente y renombra", async () => {
    seed(1440);
    const renameConversation = vi.fn();
    useNexoStore.setState({ renameConversation });
    render(<TitleBar />);
    fireEvent.click(within(await openTitleMenu()).getByRole("menuitem", { name: "Renombrar" }));
    const dialog = await screen.findByRole("dialog", {}, SLOW);
    const input = within(dialog).getByRole("textbox") as HTMLInputElement;
    expect(input.value).toBe("Conv a");
    // El puente rechaza titulos de mas de 200 caracteres: el campo no deja escribirlos (si no, se perdia el texto al enviar).
    expect(input.getAttribute("maxlength")).toBe("200");
    fireEvent.change(input, { target: { value: "Nuevo nombre" } });
    fireEvent.submit(input.closest("form")!);
    expect(renameConversation).toHaveBeenCalledWith("a", "Nuevo nombre");
  });

  it("Abrir carpeta usa openAsProject", async () => {
    seed(1440);
    const openAsProject = vi.fn().mockResolvedValue(undefined);
    useNexoStore.setState({ workspace: "C:/proyectos/nexo", openAsProject });
    render(<TitleBar />);
    fireEvent.click(within(await openTitleMenu()).getByRole("menuitem", { name: /Abrir/ }));
    await waitFor(() => expect(openAsProject).toHaveBeenCalledTimes(1), SLOW);
  });
});
