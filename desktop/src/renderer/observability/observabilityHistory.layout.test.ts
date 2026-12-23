// Regresion de la matriz visual de la Ola 8: el registro historico reutilizaba `.obs-log-row`, cuyo CSS posiciona
// de forma absoluta las filas de la lista virtualizada, y apilaba todas las lineas sobre el encabezado de la pantalla.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(resolve(process.cwd(), path), "utf8").replace(/\r\n/g, "\n");
const css = read("src/renderer/observability/observability.css").replace(/\/\*[\s\S]*?\*\//gu, "");
const history = read("src/renderer/observability/ObservabilityHistory.tsx");

function rule(selector: string): string {
  const match = new RegExp(`(?:^|[\\s,}])${selector.replace(".", "\\.")}\\s*(?:,[^{]*)?\\{([^}]*)\\}`, "mu").exec(css);
  if (!match) throw new Error(`sin regla ${selector}`);
  return match[1];
}

describe("registro historico de Observabilidad", () => {
  it("las filas del historial usan su propia clase, en flujo normal", () => {
    expect(history).toContain('className="obs-hist-row"');
    expect(history).not.toContain("obs-log-row");
    expect(rule(".obs-hist-row")).not.toMatch(/position:\s*absolute/u);
  });

  it("el posicionamiento absoluto queda reservado a las filas virtualizadas", () => {
    expect(css).toMatch(/\.obs-feed-row,\s*\.obs-log-row\s*\{[^}]*position:\s*absolute/u);
  });
});
