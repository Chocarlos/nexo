// Aplica las preferencias de apariencia al documento: tema (siguiendo al sistema
// por defecto), densidad, acento e idioma. Avisa al proceso main del tema efectivo
// para que pinte la zona de controles nativos de la ventana con los mismos colores.
import { useEffect, useState } from "react";
import { getBridge } from "../bridge";
import { setLanguage, systemLanguage } from "../i18n";
import { useUiStore } from "../uiStore";

export type EffectiveTheme = "dark" | "light";

const DARK_QUERY = "(prefers-color-scheme: dark)";

function systemPrefersDark(): boolean {
  try { return globalThis.matchMedia?.(DARK_QUERY).matches ?? true; } catch { return true; }
}

export function useSystemDark(): boolean {
  const [dark, setDark] = useState(systemPrefersDark);
  useEffect(() => {
    let media: MediaQueryList | undefined;
    try { media = globalThis.matchMedia?.(DARK_QUERY); } catch { media = undefined; }
    if (!media) return undefined;
    const onChange = (event: MediaQueryListEvent) => setDark(event.matches);
    media.addEventListener("change", onChange);
    return () => media?.removeEventListener("change", onChange);
  }, []);
  return dark;
}

export function useEffectiveTheme(): EffectiveTheme {
  const mode = useUiStore((state) => state.prefs.themeMode);
  const systemDark = useSystemDark();
  return mode === "system" ? (systemDark ? "dark" : "light") : mode;
}

export function useAppearance(): EffectiveTheme {
  const theme = useEffectiveTheme();
  const density = useUiStore((state) => state.prefs.density);
  const accent = useUiStore((state) => state.prefs.accent);
  const language = useUiStore((state) => state.prefs.language);
  const motion = useUiStore((state) => state.prefs.motion);

  useEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-theme", theme);
    getBridge()?.setChromeTheme?.(theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.setAttribute("data-density", density);
  }, [density]);

  useEffect(() => {
    document.documentElement.setAttribute("data-accent", accent);
  }, [accent]);

  useEffect(() => {
    if (motion === "system") document.documentElement.removeAttribute("data-motion");
    else document.documentElement.setAttribute("data-motion", motion);
  }, [motion]);

  useEffect(() => {
    setLanguage(language === "system" ? systemLanguage(globalThis.navigator?.language) : language);
  }, [language]);

  return theme;
}
