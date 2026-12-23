// Marco de la ventana para la barra de titulo propia (direccion visual v1).
// Windows y Linux: titleBarStyle "hidden" + titleBarOverlay, de modo que el SO pinta
// minimizar/maximizar/cerrar (con Snap Layouts en Windows 11) con nuestros colores y
// el renderer dibuja el resto de la barra de 44 px. macOS: semaforos integrados.
// El renderer solo puede pedir un tema por nombre; los colores viven aqui.
import type { BrowserWindowConstructorOptions } from "electron";

export type ChromeTheme = "dark" | "light";

export const TITLE_BAR_HEIGHT = 44;

const COLORS: Record<ChromeTheme, { color: string; symbolColor: string; background: string }> = {
  dark: { color: "#121211", symbolColor: "#b3b3ad", background: "#121211" },
  light: { color: "#ecece8", symbolColor: "#4c4c47", background: "#ecece8" },
};

export function chromeColors(theme: ChromeTheme): { color: string; symbolColor: string; height: number } {
  const { color, symbolColor } = COLORS[theme];
  return { color, symbolColor, height: TITLE_BAR_HEIGHT };
}

export function chromeBackground(theme: ChromeTheme): string {
  return COLORS[theme].background;
}

export function usesTitleBarOverlay(platform: NodeJS.Platform): boolean {
  return platform === "win32" || platform === "linux";
}

export function windowChromeOptions(platform: NodeJS.Platform, dark: boolean): BrowserWindowConstructorOptions {
  const theme: ChromeTheme = dark ? "dark" : "light";
  const backgroundColor = chromeBackground(theme);
  if (platform === "darwin") {
    return { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 14, y: 15 }, backgroundColor };
  }
  if (usesTitleBarOverlay(platform)) {
    return { titleBarStyle: "hidden", titleBarOverlay: chromeColors(theme), backgroundColor };
  }
  return { backgroundColor };
}

/** Valida el payload del renderer: solo { theme: "dark" | "light" }, sin claves extra. */
export function parseChromeThemePayload(payload: unknown): ChromeTheme | null {
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) return null;
  const record = payload as Record<string, unknown>;
  const keys = Object.keys(record);
  if (keys.length !== 1 || keys[0] !== "theme") return null;
  return record.theme === "dark" || record.theme === "light" ? record.theme : null;
}
