// El CSS global debe cargarse antes que cualquier modulo que importe CSS de
// componente (App -> shell.css, ui.css, composer.css...). Si App se importa antes,
// nexo.css queda despues y anula reglas de igual especificidad (p. ej.
// `.tb-engine{display:none}` a <=900 px frente a `.chip{display:inline-flex}`).
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const GLOBAL_CSS = ["./design/theme.css", "./design/nexo.css"];

describe("orden del CSS global", () => {
  for (const entry of ["main.tsx", "__mock.tsx"]) {
    it(`${entry} importa theme/nexo.css antes que App`, () => {
      const source = readFileSync(resolve(process.cwd(), "src/renderer", entry), "utf8").replace(/\r\n/g, "\n");
      const appImport = source.indexOf('from "./App"');
      expect(appImport).toBeGreaterThan(0);
      let previous = -1;
      for (const sheet of GLOBAL_CSS) {
        const at = source.indexOf(`import "${sheet}"`);
        expect(at, sheet).toBeGreaterThan(previous);
        expect(at, `${sheet} antes que App`).toBeLessThan(appImport);
        previous = at;
      }
    });
  }
});
