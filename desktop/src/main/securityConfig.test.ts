import fs from "node:fs";

import { describe, expect, it } from "vitest";

const read = (relativePath: string): string => fs.readFileSync(new URL(relativePath, import.meta.url), "utf8");

describe("configuracion de seguridad empaquetada", () => {
  it("mantiene aislado y sandboxed el renderer sin Node ni webSecurity desactivado", () => {
    const main = read("./main.ts");
    expect(main).toMatch(/contextIsolation:\s*true/u);
    expect(main).toMatch(/nodeIntegration:\s*false/u);
    expect(main).toMatch(/sandbox:\s*true/u);
    expect(main).toMatch(/webSecurity:\s*true/u);
    expect(main).not.toMatch(/allowRunningInsecureContent:\s*true/u);
  });

  it("mantiene CSP de produccion restrictiva y fuses/ASAR de integridad", () => {
    const html = read("../../index.html");
    const builder = read("../../electron-builder.yml");
    expect(html).toMatch(/http-equiv="Content-Security-Policy"/u);
    expect(html).toMatch(/script-src 'self'/u);
    expect(html).toMatch(/connect-src 'self'/u);
    expect(builder).toMatch(/^asar:\s*true$/mu);
    expect(builder).toMatch(/^\s+runAsNode:\s*false$/mu);
    expect(builder).toMatch(/^\s+enableNodeOptionsEnvironmentVariable:\s*false$/mu);
    expect(builder).toMatch(/^\s+enableNodeCliInspectArguments:\s*false$/mu);
    expect(builder).toMatch(/^\s+enableEmbeddedAsarIntegrityValidation:\s*true$/mu);
    expect(builder).toMatch(/^\s+onlyLoadAppFromAsar:\s*true$/mu);
  });

  it("no expone APIs IPC crudas al renderer", () => {
    const preload = read("../preload/preload.ts");
    expect(preload).toMatch(/contextBridge\.exposeInMainWorld\("nexo",\s*api\)/u);
    expect(preload).not.toMatch(/exposeInMainWorld\([^\n]*(?:ipcRenderer|electron)/iu);
  });
});
