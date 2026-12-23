import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Regresion (ProjectMem #0013): el Desktop no debe activar por su cuenta el
// almacen de credenciales en archivo (base64 reversible). El sidecar hereda
// process.env, asi que solo un opt-in explicito del usuario puede habilitarlo.
describe("politica de credenciales del proceso main", () => {
  const mainSource = readFileSync(join(__dirname, "main.ts"), "utf-8");

  it("no fija NEXO_ALLOW_FILE_CREDENTIALS por defecto", () => {
    expect(mainSource).not.toMatch(/NEXO_ALLOW_FILE_CREDENTIALS[^\n]*\?\?\s*["']1["']/);
    expect(mainSource).not.toMatch(/NEXO_ALLOW_FILE_CREDENTIALS\s*:/);
  });
});
