// E2E del renderer sobre el mock (mock.html, sin sidecar) con Playwright + axe.
// Playwright re-evalua este archivo en cada worker: el puerto libre se busca UNA vez en el
// proceso principal y se hereda por NEXO_E2E_PORT, para que servidor y tests coincidan.
import { execFileSync } from "node:child_process";
import { defineConfig } from "@playwright/test";

const portProbe = "const net=require('node:net');let p=5900;function check(){if(p>5999)process.exit(1);const s=net.createServer();s.once('error',()=>{p++;check()});s.listen(p,'127.0.0.1',()=>s.close(()=>process.stdout.write(String(p))))}check()";
process.env.NEXO_E2E_PORT ??= execFileSync(process.execPath, ["-e", portProbe], { encoding: "utf8" }).trim();
const port = Number(process.env.NEXO_E2E_PORT);
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  // Calienta Vite (transformaciones y optimizacion de dependencias) antes de los tests:
  // en frio la primera carga recarga la pagina y los tests concurrentes agotaban el plazo.
  globalSetup: "./e2e/global-setup.ts",
  timeout: 60_000,
  outputDir: "./test-results",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: {
    baseURL,
    browserName: "chromium",
    viewport: { width: 1440, height: 1000 },
    locale: "es-ES",
    timezoneId: "UTC",
    trace: "retain-on-failure",
  },
  webServer: {
    command: `npx vite --config e2e/vite.e2e.config.ts --host 127.0.0.1 --port ${port} --strictPort`,
    url: `${baseURL}/mock.html`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
