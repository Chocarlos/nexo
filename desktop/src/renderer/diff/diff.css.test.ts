// Reglas de diseno de diff.css: solo tokens, motion solo transform/opacity y contraste
// AA (4.5:1) del texto del visor en tema claro y oscuro, calculado con los tokens reales.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(process.cwd(), "src/renderer/diff/diff.css"), "utf8").replace(/\r\n/g, "\n");
const theme = readFileSync(resolve(process.cwd(), "src/renderer/design/theme.css"), "utf8").replace(/\r\n/g, "\n");
const code = css.replace(/\/\*[\s\S]*?\*\//gu, "");

type Rgba = [number, number, number, number];

function tokens(selector: string): Record<string, string> {
  const block = new RegExp(`${selector.replace(/[[\]]/gu, "\\$&")}\\s*\\{([^}]*)\\}`, "u").exec(theme);
  if (!block) throw new Error(`sin bloque ${selector}`);
  const out: Record<string, string> = {};
  for (const m of block[1].matchAll(/--([\w-]+):\s*([^;]+);/gu)) out[m[1]] = m[2].trim();
  return out;
}

function color(value: string): Rgba {
  const hex = /^#([0-9a-f]{6})$/iu.exec(value);
  if (hex) return [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16)).concat(1) as Rgba;
  const rgba = /^rgba\(([^)]+)\)$/u.exec(value);
  if (rgba) return rgba[1].split(",").map(Number) as Rgba;
  throw new Error(`color no soportado: ${value}`);
}

function over(fg: Rgba, bg: Rgba): Rgba {
  return [0, 1, 2].map((i) => fg[i] * fg[3] + bg[i] * (1 - fg[3])).concat(1) as Rgba;
}

function luminance([r, g, b]: Rgba): number {
  const lin = (c: number) => ((c /= 255) <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrast(a: Rgba, b: Rgba): number {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/** Token de color (`var(--x)`) de la propiedad `prop` en la regla cuyo selector es exactamente `selector`. */
function ruleVar(selector: string, prop: string): string {
  for (const m of code.matchAll(/([^{}]+)\{([^}]*)\}/gu)) {
    const selectors = m[1].split(",").map((s) => s.trim().replace(/\s+/gu, " "));
    if (!selectors.includes(selector)) continue;
    const decl = new RegExp(`(?:^|;)\\s*${prop}:\\s*var\\(--([\\w-]+)\\)`, "u").exec(m[2]);
    if (decl) return decl[1];
  }
  throw new Error(`sin ${prop} en ${selector}`);
}

describe("diff.css", () => {
  it("solo usa colores de los tokens", () => {
    expect(code).not.toMatch(/#[0-9a-f]{3,8}\b/iu);
    expect(code).not.toMatch(/\b(?:rgba?|hsla?|oklch|color-mix)\(/iu);
  });

  it("no anima nada fuera de transform/opacity", () => {
    expect(code).not.toMatch(/@keyframes/u);
    for (const m of code.matchAll(/transition(?:-property)?:\s*([^;]+);/gu)) {
      for (const part of m[1].split(",")) expect(part.trim().split(/\s+/u)[0]).toMatch(/^(?:transform|opacity|none)$/u);
    }
  });

  it("las reglas de columnas usan combinador de hijo (el marcador de fin de linea no las hereda)", () => {
    expect(code).not.toMatch(/\.dl(?:\.\w+)? span:nth-child/u);
  });

  for (const theme of ['[data-theme="dark"]', '[data-theme="light"]'] as const) {
    it(`contraste AA del texto del visor en ${theme}`, () => {
      const t = tokens(theme);
      const main = color(t.main);
      const bg = (name: string) => over(color(t[name]), main);
      const fg = (name: string) => color(t[name]);
      const pairs: Array<[string, Rgba, Rgba]> = [
        ["contexto", fg(ruleVar(".dv .dl.ctx", "color")), main],
        ["numeros en contexto", fg(ruleVar(".dv .dl > span:nth-child(-n + 2)", "color")), main],
        ["numeros en alta", fg(ruleVar(".dv .dl.add > span:nth-child(-n + 2)", "color")), bg("addbg")],
        ["numeros en baja", fg(ruleVar(".dv .dl.del > span:nth-child(-n + 2)", "color")), bg("delbg")],
        ["texto en alta", fg(ruleVar(".dv .dl.add", "color")), bg("addbg")],
        ["texto en baja", fg(ruleVar(".dv .dl.del", "color")), bg("delbg")],
        ["fin de linea en contexto", fg(ruleVar(".dv-nonl", "color")), main],
        ["fin de linea en alta", fg(ruleVar(".dv .dl.add .dv-nonl", "color")), bg("addbg")],
        ["fin de linea en baja", fg(ruleVar(".dv .dl.del .dv-nonl", "color")), bg("delbg")],
        ["cabecera de hunk", fg(ruleVar(".dv .hunk", "color")), color(t[ruleVar(".dv .hunk", "background")])],
        ["aviso de diff danado", fg(ruleVar(".dv-warn", "color")), bg(ruleVar(".dv-warn", "background"))],
      ];
      for (const [label, a, b] of pairs) expect(contrast(a, b), label).toBeGreaterThanOrEqual(4.5);
    });
  }
});
