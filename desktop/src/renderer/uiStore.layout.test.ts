import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { DEFAULT_PREFS, selectPanelWidth, selectSidebarWidth, useUiStore } from "./uiStore";
import { PANEL_MIN, SIDEBAR_MAX, SIDEBAR_MIN } from "./shell/layoutLimits";

const LAYOUT_KEY = "nexo.desktop.layout.v1";
const ui = () => useUiStore.getState();
const reset = (viewport = 1600) => {
  localStorage.clear();
  useUiStore.setState({
    route: "home", history: ["home"], historyIndex: 0, viewport, sidebarVisible: true, panelOpen: true, panelTab: "changes",
    sidebarOverlayOpen: false, panelOverlayOpen: false, sidebarWidth: null, panelWidth: null, paletteOpen: false, prefs: { ...DEFAULT_PREFS },
  });
};
const saved = () => JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? "{}") as Record<string, unknown>;

describe("uiStore: anchos de columna", () => {
  beforeEach(() => reset());
  afterEach(() => localStorage.clear());

  it("por defecto no hay ancho elegido y el CSS manda", () => {
    expect(selectSidebarWidth(ui())).toBeNull();
    expect(selectPanelWidth(ui())).toBeNull();
  });

  it("fija, recorta a los limites y persiste el ancho", () => {
    ui().setColumnWidth("sidebar", 330);
    expect(ui().sidebarWidth).toBe(330);
    expect(saved().sidebarWidth).toBe(330);
    ui().setColumnWidth("sidebar", 5000);
    expect(ui().sidebarWidth).toBe(SIDEBAR_MAX);
    ui().setColumnWidth("sidebar", 1);
    expect(ui().sidebarWidth).toBe(SIDEBAR_MIN);
    ui().setColumnWidth("panel", 10);
    expect(ui().panelWidth).toBe(PANEL_MIN);
  });

  it("con null restablece al valor por defecto", () => {
    ui().setColumnWidth("panel", 600);
    ui().setColumnWidth("panel", null);
    expect(ui().panelWidth).toBeNull();
    expect(saved().panelWidth).toBeNull();
  });

  it("durante un arrastre no escribe en localStorage; al soltar se guarda con persistLayout", () => {
    ui().setColumnWidth("sidebar", 300, false);
    ui().setColumnWidth("sidebar", 310, false);
    expect(ui().sidebarWidth).toBe(310);
    expect(localStorage.getItem(LAYOUT_KEY)).toBeNull();
    ui().persistLayout();
    expect(saved().sidebarWidth).toBe(310);
  });

  it("un valor igual al actual no vuelve a escribir", () => {
    ui().setColumnWidth("sidebar", 300);
    localStorage.clear();
    ui().setColumnWidth("sidebar", 300);
    expect(localStorage.getItem(LAYOUT_KEY)).toBeNull();
  });

  it("los cajones superpuestos de ventanas estrechas no se redimensionan", () => {
    reset(1000);
    ui().setColumnWidth("panel", 600);
    expect(selectPanelWidth(ui())).toBeNull();
    reset(800);
    ui().setColumnWidth("sidebar", 330);
    expect(selectSidebarWidth(ui())).toBeNull();
  });

  it("al estrechar la ventana el ancho guardado se recorta y no se pierde", () => {
    ui().setColumnWidth("panel", 700);
    expect(selectPanelWidth(ui())).toBe(700);
    ui().setViewport(1180);
    const shrunk = selectPanelWidth(ui());
    expect(shrunk).not.toBeNull();
    expect(shrunk as number).toBeLessThan(700);
    expect(ui().panelWidth).toBe(700);
    ui().setViewport(1600);
    expect(selectPanelWidth(ui())).toBe(700);
  });

  it("los alternadores de visibilidad conservan los anchos en el layout guardado", () => {
    ui().setColumnWidth("sidebar", 320);
    ui().toggleSidebar();
    expect(saved()).toMatchObject({ sidebarVisible: false, sidebarWidth: 320 });
  });
});

describe("uiStore: paleta global", () => {
  beforeEach(() => reset());

  it("abre y cierra sin tocar el resto del estado y es transitoria", () => {
    ui().setPaletteOpen(true);
    expect(ui().paletteOpen).toBe(true);
    ui().setPaletteOpen(true);
    ui().setPaletteOpen(false);
    expect(ui().paletteOpen).toBe(false);
    expect(localStorage.getItem(LAYOUT_KEY)).toBeNull();
  });
});
