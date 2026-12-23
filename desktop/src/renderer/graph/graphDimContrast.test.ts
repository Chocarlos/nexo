// El grafo atenua los nodos fuera del foco. La matriz visual de la Ola 8 midio 2,05:1 en la etiqueta de un nodo
// atenuado (opacity 0.32 sobre todo el grupo): la forma puede desvanecerse, el texto debe seguir cumpliendo AA.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(resolve(process.cwd(), path), "utf8").replace(/\r\n/g, "\n");
const theme = read("src/renderer/design/theme.css");
const graph = read("src/renderer/graph/graph.css");

function tokens(selector: string): Record<string, string> {
  const start = theme.indexOf(selector);
  const body = theme.slice(theme.indexOf("{", start) + 1, theme.indexOf("}", start));
  const result: Record<string, string> = {};
  for (const match of body.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6})/giu)) result[match[1]] = match[2];
  return result;
}
const channel = (hex: string, index: number) => parseInt(hex.slice(1 + index * 2, 3 + index * 2), 16);
function luminance(rgb: number[]): number {
  const [r, g, b] = rgb.map((value) => {
    const unit = value / 255;
    return unit <= 0.04045 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

describe("contraste de las etiquetas de nodos atenuados del grafo", () => {
  const rule = graph.match(/\.gr \.gnode\.dim text \{ opacity: ([\d.]+); \}/u);
  it("la regla de texto atenuado existe y no atenua todo el grupo", () => {
    expect(rule).not.toBeNull();
    expect(graph).toMatch(/\.gr \.gnode\.dim \{ opacity: 1; \}/u);
  });
  for (const [name, selector] of [["oscuro", ':root,\n[data-theme="dark"] {'], ["claro", '[data-theme="light"] {']] as const) {
    it(`${name}: --tx atenuado sobre --s1 >= 4.5`, () => {
      const t = tokens(selector);
      const opacity = Number(rule?.[1]);
      const ink = [0, 1, 2].map((i) => Math.round(channel(t.tx, i) * opacity + channel(t.s1, i) * (1 - opacity)));
      const back = [0, 1, 2].map((i) => channel(t.s1, i));
      const [hi, lo] = [luminance(ink), luminance(back)].sort((a, b) => b - a);
      expect((hi + 0.05) / (lo + 0.05)).toBeGreaterThanOrEqual(4.5);
    });
  }
});
