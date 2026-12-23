import { describe, expect, it } from "vitest";
import { i18n, systemLanguage } from "./index";

function keys(value: unknown, prefix = ""): string[] {
  if (!value || typeof value !== "object") return [prefix];
  return Object.entries(value as Record<string, unknown>).flatMap(([key, child]) => keys(child, prefix ? `${prefix}.${key}` : key)).sort();
}

describe("i18n", () => {
  it("sigue al idioma del sistema con espanol por defecto", () => {
    expect(systemLanguage("en-US")).toBe("en");
    expect(systemLanguage("es-ES")).toBe("es");
    expect(systemLanguage("fr-FR")).toBe("es");
    expect(systemLanguage(undefined)).toBe("es");
  });

  it("es y en tienen exactamente las mismas claves en cada area", () => {
    const es = i18n.getDataByLanguage("es") ?? {};
    const en = i18n.getDataByLanguage("en") ?? {};
    expect(Object.keys(en).sort()).toEqual(Object.keys(es).sort());
    for (const area of Object.keys(es)) expect(keys(en[area]), area).toEqual(keys(es[area]));
  });

  it("los modos de trabajo no prometen un bloqueo de escrituras que el runtime no aplica", () => {
    const forbidden = /sin modificar|sin tocar|without (changing|modifying|touching)|read-only|solo lectura/i;
    for (const lang of ["es", "en"]) {
      const mode = (i18n.getDataByLanguage(lang)?.conversation as unknown as { composer: { mode: Record<string, string> } }).composer.mode;
      for (const key of ["exploreHint", "planHint", "reviewHint"]) expect(mode[key], `${lang}.${key}`).not.toMatch(forbidden);
      expect(mode.exploreHint).toMatch(lang === "es" ? /aún no impide escrituras/ : /does not block writes yet/);
      expect(mode.planHint).toMatch(lang === "es" ? /aún no bloquea escrituras/ : /does not block writes yet/);
    }
  });
});
