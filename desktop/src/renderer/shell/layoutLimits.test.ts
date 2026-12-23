import { describe, expect, it } from "vitest";
import {
  MAIN_MIN, PANEL_AUTO_ESTIMATE, PANEL_MAX, PANEL_MIN, RAIL_WIDTH, SIDEBAR_DEFAULT, SIDEBAR_MAX, SIDEBAR_MIN,
  clampWidth, effectiveWidth, parseStoredWidth, widthBounds, type WidthContext,
} from "./layoutLimits";

const wide: WidthContext = { viewport: 1600, sidebarDocked: true, panelDocked: true, sidebarWidth: null, panelWidth: null };

describe("limites de los separadores", () => {
  it("en una ventana ancha los topes son los absolutos de cada columna", () => {
    expect(widthBounds("sidebar", wide)).toEqual({ min: SIDEBAR_MIN, max: SIDEBAR_MAX });
    expect(widthBounds("panel", wide)).toEqual({ min: PANEL_MIN, max: PANEL_MAX });
  });

  it("la transcripcion conserva siempre su ancho minimo", () => {
    // 1280 px con riel, barra por defecto y panel automatico: lo que sobra para ampliar el panel.
    const ctx: WidthContext = { ...wide, viewport: 1280 };
    const room = 1280 - RAIL_WIDTH - SIDEBAR_DEFAULT - MAIN_MIN;
    expect(widthBounds("panel", ctx).max).toBe(Math.min(PANEL_MAX, room));
    const widest = clampWidth("panel", 9999, ctx);
    expect(RAIL_WIDTH + SIDEBAR_DEFAULT + widest + MAIN_MIN).toBeLessThanOrEqual(1280);
  });

  it("ampliar una columna tiene en cuenta el ancho ya elegido de la otra", () => {
    const ctx: WidthContext = { ...wide, viewport: 1500, panelWidth: 600 };
    const widestSidebar = clampWidth("sidebar", 9999, ctx);
    expect(RAIL_WIDTH + widestSidebar + 600 + MAIN_MIN).toBeLessThanOrEqual(1500);
    // Y si la ventana es tan justa que no cabe ni el minimo, la barra se queda en su minimo.
    expect(clampWidth("sidebar", 9999, { ...ctx, viewport: 1200 })).toBe(SIDEBAR_MIN);
  });

  it("si ni el minimo cabe se respeta el minimo, nunca un ancho menor", () => {
    const tiny: WidthContext = { ...wide, viewport: 700 };
    expect(widthBounds("panel", tiny)).toEqual({ min: PANEL_MIN, max: PANEL_MIN });
    expect(clampWidth("panel", 10, tiny)).toBe(PANEL_MIN);
  });

  it("una columna oculta o superpuesta no resta espacio a la otra", () => {
    const sidebarOnly: WidthContext = { ...wide, viewport: 1000, panelDocked: false };
    const both: WidthContext = { ...wide, viewport: 1000 };
    expect(widthBounds("sidebar", sidebarOnly).max).toBeGreaterThan(widthBounds("sidebar", both).max);
    expect(PANEL_AUTO_ESTIMATE).toBeGreaterThan(0);
  });

  it("clampWidth redondea y tolera valores no finitos", () => {
    expect(clampWidth("sidebar", 300.6, wide)).toBe(301);
    expect(clampWidth("sidebar", Number.NaN, wide)).toBe(SIDEBAR_MIN);
    expect(clampWidth("sidebar", Number.POSITIVE_INFINITY, wide)).toBe(SIDEBAR_MIN);
    expect(clampWidth("panel", -50, wide)).toBe(PANEL_MIN);
  });

  it("sin ancho guardado manda CSS; con uno guardado se recorta a la ventana actual", () => {
    expect(effectiveWidth("sidebar", wide)).toBeNull();
    expect(effectiveWidth("panel", { ...wide, panelWidth: 700 })).toBe(700);
    // Ventana mas pequena que cuando se guardo: el ancho se recorta, no desborda.
    const shrunk: WidthContext = { ...wide, viewport: 1150, panelWidth: 700 };
    const value = effectiveWidth("panel", shrunk);
    expect(value).not.toBeNull();
    expect(value as number).toBeLessThan(700);
    expect(RAIL_WIDTH + SIDEBAR_DEFAULT + (value as number) + MAIN_MIN).toBeLessThanOrEqual(1150);
  });

  it("parseStoredWidth descarta basura de localStorage", () => {
    expect(parseStoredWidth("sidebar", 300)).toBe(300);
    expect(parseStoredWidth("sidebar", 300.4)).toBe(300);
    for (const raw of ["300", null, undefined, Number.NaN, Number.POSITIVE_INFINITY, {}, SIDEBAR_MIN - 1, SIDEBAR_MAX + 1]) {
      expect(parseStoredWidth("sidebar", raw)).toBeNull();
    }
    expect(parseStoredWidth("panel", PANEL_MAX + 1)).toBeNull();
    expect(parseStoredWidth("panel", PANEL_MIN)).toBe(PANEL_MIN);
  });
});
