import { describe, expect, it } from "vitest";
import { chromeColors, parseChromeThemePayload, windowChromeOptions } from "./windowChrome";

describe("marco de la ventana v1", () => {
  it("Windows y Linux ocultan la barra nativa y dejan los controles del SO con nuestros colores", () => {
    for (const platform of ["win32", "linux"] as const) {
      expect(windowChromeOptions(platform, true)).toEqual({ titleBarStyle: "hidden", titleBarOverlay: { color: "#121211", symbolColor: "#b3b3ad", height: 44 }, backgroundColor: "#121211" });
      expect(windowChromeOptions(platform, false)).toEqual({ titleBarStyle: "hidden", titleBarOverlay: { color: "#ecece8", symbolColor: "#4c4c47", height: 44 }, backgroundColor: "#ecece8" });
    }
  });

  it("macOS integra los semaforos sin overlay", () => {
    const options = windowChromeOptions("darwin", true);
    expect(options.titleBarStyle).toBe("hiddenInset");
    expect(options.trafficLightPosition).toEqual({ x: 14, y: 15 });
    expect(options.titleBarOverlay).toBeUndefined();
  });

  it("los colores salen de la tabla interna, no del renderer", () => {
    expect(chromeColors("dark")).toEqual({ color: "#121211", symbolColor: "#b3b3ad", height: 44 });
  });

  it("solo acepta { theme } con un valor conocido y sin claves extra", () => {
    expect(parseChromeThemePayload({ theme: "dark" })).toBe("dark");
    expect(parseChromeThemePayload({ theme: "light" })).toBe("light");
    for (const bad of [null, "dark", ["dark"], {}, { theme: "blue" }, { theme: "dark", color: "#f00" }, { color: "#f00" }, { theme: 1 }]) {
      expect(parseChromeThemePayload(bad)).toBeNull();
    }
  });
});
