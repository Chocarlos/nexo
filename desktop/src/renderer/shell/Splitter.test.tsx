import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, selectPanelWidth, useUiStore } from "../uiStore";
import { AppShell } from "./AppShell";
import { PANEL_MAX, PANEL_MIN, SIDEBAR_DEFAULT, SIDEBAR_MAX, SIDEBAR_MIN } from "./layoutLimits";

const LAYOUT_KEY = "nexo.desktop.layout.v1";
const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: `Conv ${id}`, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function seed(width = 1600, stored: { sidebarWidth?: number | null; panelWidth?: number | null } = {}): void {
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
  localStorage.clear();
  useNexoStore.setState({ sidecarState: "ready", workspace: null });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
  useUiStore.setState({
    route: "conversation", history: ["conversation"], historyIndex: 0, sidebarVisible: true, panelOpen: true, panelTab: "changes",
    viewport: width, sidebarOverlayOpen: false, panelOverlayOpen: false, sidebarWidth: stored.sidebarWidth ?? null,
    panelWidth: stored.panelWidth ?? null, paletteOpen: false, prefs: { ...DEFAULT_PREFS },
  });
}
const ui = () => useUiStore.getState();
const sidebarSep = () => screen.getByRole("separator", { name: "Ancho de la barra lateral" });
const panelSep = () => screen.getByRole("separator", { name: "Ancho del panel lateral" });
const savedLayout = () => JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? "{}") as Record<string, unknown>;
const press = (el: HTMLElement, key: string, init: KeyboardEventInit = {}) => act(() => { fireEvent.keyDown(el, { key, ...init }); });

/** jsdom no maqueta: el panel mide 400 px y la barra lateral su ancho por defecto. */
function mockLayout(panel = 400, sidebar = SIDEBAR_DEFAULT): void {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const width = this.matches(".pane") ? panel : this.matches(".side") ? sidebar : 0;
    return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
  });
}

// jsdom no implementa PointerEvent: sin esto fireEvent.pointer* pierde clientX/pointerId.
beforeAll(() => {
  if (typeof window.PointerEvent !== "undefined") return;
  class PointerEventPolyfill extends MouseEvent {
    readonly pointerId: number;
    readonly pointerType: string;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
      this.pointerType = init.pointerType ?? "mouse";
    }
  }
  vi.stubGlobal("PointerEvent", PointerEventPolyfill);
});
beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => { cleanup(); localStorage.clear(); Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1024 }); });

describe("separadores: semantica accesible", { timeout: 20_000 }, () => {
  it("expone role=separator vertical, enfocable, con valor, limites, etiqueta y ayuda", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sidebar = sidebarSep();
    expect(sidebar.getAttribute("aria-orientation")).toBe("vertical");
    expect(sidebar.tabIndex).toBe(0);
    expect(sidebar.getAttribute("aria-valuemin")).toBe(String(SIDEBAR_MIN));
    expect(sidebar.getAttribute("aria-valuemax")).toBe(String(SIDEBAR_MAX));
    expect(sidebar.getAttribute("aria-valuenow")).toBe(String(SIDEBAR_DEFAULT));
    expect(sidebar.getAttribute("aria-valuetext")).toBe(`${SIDEBAR_DEFAULT} píxeles`);
    const hint = document.getElementById(sidebar.getAttribute("aria-describedby") ?? "");
    expect(hint?.textContent).toContain("Flechas para ajustar");
    const panel = panelSep();
    expect(panel.getAttribute("aria-valuenow")).toBe("400");
    expect(panel.getAttribute("aria-valuemin")).toBe(String(PANEL_MIN));
  });

  it("no hay separador de una columna que va como cajon superpuesto", () => {
    // 1000 px: la barra lateral va anclada y el panel es cajon; 800 px: ambos son cajones.
    seed(1000);
    mockLayout();
    const first = render(<AppShell />);
    expect(screen.getAllByRole("separator").map((el) => el.getAttribute("aria-label"))).toEqual(["Ancho de la barra lateral"]);
    first.unmount();
    seed(800);
    render(<AppShell />);
    expect(screen.queryAllByRole("separator")).toHaveLength(0);
  });

  it("entre 1101 y 1599 px (columnas ancladas) los dos separadores existen", () => {
    seed(1200);
    mockLayout();
    render(<AppShell />);
    expect(screen.getAllByRole("separator")).toHaveLength(2);
  });

  it("ocultar la barra lateral o el panel retira su separador", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    act(() => ui().toggleSidebar());
    expect(screen.queryByRole("separator", { name: "Ancho de la barra lateral" })).toBeNull();
    act(() => ui().togglePanel(false));
    expect(screen.queryByRole("separator", { name: "Ancho del panel lateral" })).toBeNull();
  });
});

describe("separadores: teclado", { timeout: 20_000 }, () => {
  it("barra lateral: ArrowRight crece 16, Mayus 64, ArrowLeft reduce y el foco no se pierde", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    sep.focus();
    press(sep, "ArrowRight");
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 16);
    press(sep, "ArrowRight", { shiftKey: true });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 16 + 64);
    press(sep, "ArrowLeft");
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 64);
    expect(document.activeElement).toBe(sep);
    expect(savedLayout().sidebarWidth).toBe(SIDEBAR_DEFAULT + 64);
  });

  it("panel: ArrowLeft lo ensancha y ArrowRight lo estrecha (crece hacia la izquierda)", () => {
    seed();
    mockLayout(400);
    render(<AppShell />);
    const sep = panelSep();
    press(sep, "ArrowLeft");
    expect(ui().panelWidth).toBe(416);
    press(sep, "ArrowRight", { shiftKey: true });
    expect(ui().panelWidth).toBe(416 - 64);
  });

  it("Inicio y Fin saltan a los limites y los valores nunca los superan", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    press(sep, "Home");
    expect(ui().sidebarWidth).toBe(SIDEBAR_MIN);
    press(sep, "ArrowLeft", { shiftKey: true });
    expect(ui().sidebarWidth).toBe(SIDEBAR_MIN);
    press(sep, "End");
    expect(ui().sidebarWidth).toBe(SIDEBAR_MAX);
    const panel = panelSep();
    press(panel, "End");
    expect(ui().panelWidth as number).toBeLessThanOrEqual(PANEL_MAX);
    expect(ui().panelWidth as number).toBeGreaterThanOrEqual(PANEL_MIN);
  });

  it("Enter y Espacio restablecen el ancho por defecto", () => {
    seed(1600, { sidebarWidth: 360, panelWidth: 600 });
    mockLayout(600, 360);
    render(<AppShell />);
    press(sidebarSep(), "Enter");
    expect(ui().sidebarWidth).toBeNull();
    press(panelSep(), " ");
    expect(ui().panelWidth).toBeNull();
    expect(savedLayout()).toMatchObject({ sidebarWidth: null, panelWidth: null });
  });

  it("otras teclas no se interceptan (Tab sigue su camino)", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const notPrevented = fireEvent.keyDown(sidebarSep(), { key: "Tab" });
    expect(notPrevented).toBe(true);
    expect(ui().sidebarWidth).toBeNull();
  });

  it("el doble clic restablece", () => {
    seed(1600, { sidebarWidth: 360 });
    mockLayout(400, 360);
    render(<AppShell />);
    fireEvent.doubleClick(sidebarSep());
    expect(ui().sidebarWidth).toBeNull();
  });
});

describe("separadores: puntero", { timeout: 20_000 }, () => {
  it("perder la captura termina y guarda el arrastre; otro puntero no lo sustituye", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 1, button: 0, pointerType: "touch" });
    fireEvent.pointerMove(sep, { clientX: 340, pointerId: 1 });
    fireEvent.pointerDown(sep, { clientX: 400, pointerId: 2, button: 0, pointerType: "touch" });
    fireEvent.pointerMove(sep, { clientX: 600, pointerId: 2 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 40);
    fireEvent.lostPointerCapture(sep, { pointerId: 1 });
    expect(sep.getAttribute("data-dragging")).toBeNull();
    expect(savedLayout().sidebarWidth).toBe(SIDEBAR_DEFAULT + 40);
    fireEvent.pointerMove(sep, { clientX: 700, pointerId: 1 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 40);
  });

  it("arrastrar la barra lateral a la derecha la ensancha y solo guarda al soltar", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 1, button: 0, pointerType: "mouse" });
    expect(sep.getAttribute("data-dragging")).toBe("true");
    fireEvent.pointerMove(sep, { clientX: 360, pointerId: 1 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 60);
    fireEvent.pointerMove(sep, { clientX: 380, pointerId: 1 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 80);
    expect(localStorage.getItem(LAYOUT_KEY)).toBeNull();
    fireEvent.pointerUp(sep, { clientX: 380, pointerId: 1 });
    expect(sep.getAttribute("data-dragging")).toBeNull();
    expect(savedLayout().sidebarWidth).toBe(SIDEBAR_DEFAULT + 80);
  });

  it("arrastrar el panel hacia la izquierda lo ensancha", () => {
    seed();
    mockLayout(400);
    render(<AppShell />);
    const sep = panelSep();
    fireEvent.pointerDown(sep, { clientX: 900, pointerId: 2, button: 0, pointerType: "mouse" });
    fireEvent.pointerMove(sep, { clientX: 850, pointerId: 2 });
    expect(ui().panelWidth).toBe(450);
    fireEvent.pointerUp(sep, { pointerId: 2 });
    expect(savedLayout().panelWidth).toBe(450);
  });

  it("el arrastre se recorta a los limites y no hace falta soltar dentro del separador", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 3, button: 0, pointerType: "mouse" });
    fireEvent.pointerMove(sep, { clientX: 9000, pointerId: 3 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_MAX);
    fireEvent.pointerMove(sep, { clientX: -9000, pointerId: 3 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_MIN);
    fireEvent.pointerCancel(sep, { pointerId: 3 });
    expect(sep.getAttribute("data-dragging")).toBeNull();
  });

  it("ignora movimientos de otro puntero, el boton secundario y movimientos sin arrastre", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    fireEvent.pointerMove(sep, { clientX: 500, pointerId: 1 });
    expect(ui().sidebarWidth).toBeNull();
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 1, button: 2, pointerType: "mouse" });
    fireEvent.pointerMove(sep, { clientX: 400, pointerId: 1 });
    expect(ui().sidebarWidth).toBeNull();
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 4, button: 0, pointerType: "mouse" });
    fireEvent.pointerMove(sep, { clientX: 400, pointerId: 9 });
    expect(ui().sidebarWidth).toBeNull();
  });

  it("si el navegador no concede la captura del puntero el arrastre sigue funcionando", () => {
    seed();
    mockLayout();
    render(<AppShell />);
    const sep = sidebarSep();
    sep.setPointerCapture = () => { throw new Error("sin captura"); };
    fireEvent.pointerDown(sep, { clientX: 300, pointerId: 5, button: 0, pointerType: "mouse" });
    fireEvent.pointerMove(sep, { clientX: 340, pointerId: 5 });
    expect(ui().sidebarWidth).toBe(SIDEBAR_DEFAULT + 40);
  });
});

describe("separadores: aplicacion al layout", { timeout: 20_000 }, () => {
  it("el ancho elegido llega a la shell como variables CSS y data-pane-w", () => {
    seed(1600, { sidebarWidth: 330, panelWidth: 560 });
    mockLayout(560, 330);
    const { container } = render(<AppShell />);
    const shell = container.querySelector<HTMLElement>(".shell");
    expect(shell?.style.getPropertyValue("--side-w")).toBe("330px");
    expect(shell?.style.getPropertyValue("--pane-w")).toBe("560px");
    expect(shell?.hasAttribute("data-pane-w")).toBe(true);
  });

  it("sin ajuste no se define ninguna variable y manda el CSS actual", () => {
    seed();
    mockLayout();
    const { container } = render(<AppShell />);
    const shell = container.querySelector<HTMLElement>(".shell");
    expect(shell?.style.getPropertyValue("--side-w")).toBe("");
    expect(shell?.style.getPropertyValue("--pane-w")).toBe("");
    expect(shell?.hasAttribute("data-pane-w")).toBe(false);
  });

  it("al estrechar la ventana el panel guardado se recorta y no se pierde la preferencia", () => {
    seed(1600, { panelWidth: 700 });
    mockLayout(700);
    const { container } = render(<AppShell />);
    expect(container.querySelector<HTMLElement>(".shell")?.style.getPropertyValue("--pane-w")).toBe("700px");
    act(() => ui().setViewport(1180));
    const shrunk = selectPanelWidth(ui());
    expect(container.querySelector<HTMLElement>(".shell")?.style.getPropertyValue("--pane-w")).toBe(`${shrunk}px`);
    expect(shrunk as number).toBeLessThan(700);
    expect(ui().panelWidth).toBe(700);
    expect(panelSep().getAttribute("aria-valuenow")).toBe(String(shrunk));
    expect(panelSep().getAttribute("aria-valuetext")).toBe(`${shrunk} píxeles`);
  });

  it("una preferencia corrupta en localStorage se descarta al arrancar", async () => {
    localStorage.setItem(LAYOUT_KEY, JSON.stringify({ sidebarWidth: "ancho", panelWidth: 99999, sidebarVisible: true }));
    vi.resetModules();
    const fresh = await import("../uiStore");
    expect(fresh.useUiStore.getState().sidebarWidth).toBeNull();
    expect(fresh.useUiStore.getState().panelWidth).toBeNull();
  });
});

describe("separadores: CSS", () => {
  const css = readFileSync(resolve(process.cwd(), "src/renderer/shell/shell.css"), "utf8").replace(/\r\n/g, "\n");

  it("sin movimiento no hay transicion en el realce del separador", () => {
    expect(css).toMatch(/prefers-reduced-motion: reduce\)\s*\{\s*\.splitter::after \{ transition: none; \}/);
    expect(css).toContain(':root[data-motion="reduced"] .splitter::after { transition: none; }');
  });

  it("los separadores se ocultan donde las columnas son cajones", () => {
    expect(css).toMatch(/max-width: 1100px\)\s*\{\s*\.splitter-slot\[data-kind="panel"\] \{ display: none; \}/);
    expect(css).toMatch(/max-width: 900px\)\s*\{\s*\.splitter-slot\[data-kind="sidebar"\] \{ display: none; \}/);
  });

  it("la barra lateral usa --side-w con respaldo en --nav-w y el panel fijo respeta --pane-w", () => {
    expect(css).toContain(".side { flex: 0 0 var(--side-w, var(--nav-w));");
    expect(css).toContain(".shell[data-pane-w] .pane { flex: 0 0 var(--pane-w); max-width: none; }");
  });
});

describe("separadores: limites vivos", { timeout: 20_000 }, () => {
  it("al ensanchar el panel baja el maximo anunciado de la barra lateral", () => {
    seed(1300);
    mockLayout();
    render(<AppShell />);
    const before = Number(sidebarSep().getAttribute("aria-valuemax"));
    act(() => ui().setColumnWidth("panel", 700));
    const after = Number(sidebarSep().getAttribute("aria-valuemax"));
    expect(after).toBeLessThan(before);
  });
});
