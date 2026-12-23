// QA opt-in con un navegador ya instalado; no descarga ni sustituye browsers.
// NEXO_QA_BROWSER debe apuntar al ejecutable. El resultado es renderer mock,
// no certificacion del Chromium de Electron ni de la revision fijada por Playwright.
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "@playwright/test";
import base from "../playwright.config";

const executablePath = process.env.NEXO_QA_BROWSER;
if (!executablePath || !existsSync(executablePath)) throw new Error("NEXO_QA_BROWSER debe apuntar a un navegador Chromium instalado.");
if (!base.webServer || Array.isArray(base.webServer)) throw new Error("Se requiere el servidor mock de la configuracion base.");

export default defineConfig({
  ...base,
  testDir: __dirname,
  outputDir: resolve(__dirname, "../test-results"),
  webServer: { ...base.webServer, cwd: resolve(__dirname, "..") },
  // El setup base lanza la revision bundled sin leer launchOptions. Aqui cada
  // prueba espera la superficie real; la primera carga tambien calienta Vite.
  globalSetup: undefined,
  use: { ...base.use, launchOptions: { executablePath } },
});
