// Contraste AA (>=4.5:1, texto normal) de los tokens v1 en los dos temas: texto
// principal/secundario/terciario, estados y acentos sobre todas las superficies, y
// texto blanco sobre los rellenos (botones primarios y destructivos). Lee theme.css
// para que un cambio de token que rompa AA falle aqui.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(process.cwd(), "src/renderer/design/theme.css"), "utf8").replace(/\r\n/g, "\n");

function block(selector: string): Record<string, string> {
  const start = css.indexOf(selector);
  if (start < 0) throw new Error(`no encuentro ${selector}`);
  const body = css.slice(css.indexOf("{", start) + 1, css.indexOf("}", start));
  const tokens: Record<string, string> = {};
  for (const match of body.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6})/giu)) tokens[match[1]] = match[2];
  return tokens;
}

// Tintes translucidos de estado (--okw, --warnw, --badw): rgba(r, g, b, a) en lugar de hex.
function tints(selector: string): Record<string, [number, number, number, number]> {
  const start = css.indexOf(selector);
  const body = css.slice(css.indexOf("{", start) + 1, css.indexOf("}", start));
  const result: Record<string, [number, number, number, number]> = {};
  for (const match of body.matchAll(/--([\w-]+):\s*rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)/giu)) {
    result[match[1]] = [Number(match[2]), Number(match[3]), Number(match[4]), Number(match[5])];
  }
  return result;
}
function blend([r, g, b, alpha]: [number, number, number, number], backgroundHex: string): string {
  const mixed = [r, g, b].map((value, index) => {
    const base = parseInt(backgroundHex.slice(1 + index * 2, 3 + index * 2), 16);
    return Math.round(value * alpha + base * (1 - alpha)).toString(16).padStart(2, "0");
  });
  return `#${mixed.join("")}`;
}

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((index) => parseInt(hex.slice(index, index + 2), 16) / 255);
  const [r, g, b] = channels.map((value) => (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function ratio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const SURFACES = ["app", "side", "main", "s1", "s2", "s3"];
const TEXT = ["tx", "tx2", "tx3", "ok", "warn", "bad"];
const themes = { dark: block(':root,\n[data-theme="dark"] {'), light: block('[data-theme="light"] {') };
const themeTints = { dark: tints(':root,\n[data-theme="dark"] {'), light: tints('[data-theme="light"] {') };
const accents = ["blue", "indigo", "teal", "coral"].map((name) => ({ name, tokens: block(`[data-accent="${name}"]`) }));

describe("contraste AA de los tokens v1", () => {
  for (const [theme, tokens] of Object.entries(themes)) {
    it(`${theme}: texto y estados >= 4.5 sobre todas las superficies`, () => {
      for (const fg of TEXT) for (const bg of SURFACES) {
        expect(ratio(tokens[fg], tokens[bg]), `${theme} ${fg} sobre ${bg}`).toBeGreaterThanOrEqual(4.5);
      }
    });
    // La pildora de aviso vive dentro de un callout con el mismo tinte (Cuenta y licencia): el fondo real es el tinte
    // apilado dos veces. axe lo midio en la matriz visual (4,07:1 para --warn en oscuro) y no lo cubria el test anterior.
    // Solo se exige para el aviso (la composicion que existe en la interfaz) y sobre las superficies donde viven los
    // callouts: el area principal y las tarjetas.
    it(`${theme}: texto de aviso sobre su propio tinte apilado >= 4.5`, () => {
      const tint = themeTints[theme as "dark" | "light"].warnw;
      for (const bg of ["main", "s1", "s2"]) {
        expect(ratio(tokens.warn, blend(tint, blend(tint, tokens[bg]))), `${theme} warn sobre warnw apilado en ${bg}`).toBeGreaterThanOrEqual(4.5);
      }
    });
    it(`${theme}: cada acento como texto >= 4.5 sobre todas las superficies`, () => {
      for (const accent of accents) for (const bg of SURFACES) {
        const fg = theme === "dark" ? accent.tokens["acc-d"] : accent.tokens["acc-l"];
        expect(ratio(fg, tokens[bg]), `${theme} ${accent.name} sobre ${bg}`).toBeGreaterThanOrEqual(4.5);
      }
    });
    it(`${theme}: texto blanco sobre el relleno destructivo`, () => {
      expect(ratio("#ffffff", tokens.badf)).toBeGreaterThanOrEqual(4.5);
    });
  }
  it("el aviso del tema oscuro cumple AA sobre el fondo exacto que midio axe (#5c4729, 4,07 con el tono anterior)", () => {
    expect(ratio(themes.dark.warn, "#5c4729")).toBeGreaterThanOrEqual(4.5);
  });
  it("texto blanco sobre el relleno de cada acento", () => {
    for (const accent of accents) expect(ratio("#ffffff", accent.tokens.accf), accent.name).toBeGreaterThanOrEqual(4.5);
  });
});
