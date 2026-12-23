// Capturas de documentacion del renderer de Nexo Desktop (README y guias).
//
// Sirve mock.html (datos de ejemplo, sin Electron ni sidecar) con la config de Vite de los
// E2E y guarda WebP en docs/assets/screenshots/ para cada idioma y tema. Se vuelve a ejecutar
// cuando cambia la interfaz:
//
//   cd desktop && npm ci && node scripts/capture-doc-screenshots.mjs
//
// Variables opcionales:
//   NEXO_CAPTURE_CHROMIUM  ruta a un Chromium ya instalado (si el de Playwright no coincide).
//   NEXO_CAPTURE_OUT       carpeta de salida (por defecto ../docs/assets/screenshots).
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = resolve(process.env.NEXO_CAPTURE_OUT ?? resolve(desktopRoot, "..", "docs", "assets", "screenshots"));

// Escenas: nombre de archivo y preparacion sobre la pagina ya cargada. Los titulos de las
// conversaciones son datos del mock (iguales en los dos idiomas); los rotulos de la UI se
// buscan en es y en.
const SCENES = [
  {
    name: "desktop-home",
    prepare: async (page) => {
      await page.locator("#prompt-home").waitFor();
    },
  },
  {
    name: "desktop-conversation",
    prepare: async (page) => {
      await page.getByTitle("Corregir tests inestables de la TUI", { exact: true }).click();
      await page.getByText("def saludo(nombre: str) -> str:").first().waitFor();
    },
  },
  {
    name: "desktop-mission",
    prepare: async (page) => {
      await page.getByTitle("Subir la cobertura de la CLI", { exact: true }).click();
      await page.getByRole("button", { name: "Plan", exact: true }).first().click();
      await page.getByText("Escribir tests", { exact: true }).first().waitFor();
    },
  },
  {
    name: "desktop-inbox",
    prepare: async (page) => {
      await page.locator("nav.rail").getByRole("button", { name: /^(Bandeja de aprobaciones|Approvals inbox)/u }).click();
      await page.getByRole("heading", { name: /^(Bandeja de aprobaciones|Approvals inbox)$/u }).first().waitFor();
    },
  },
];
const VIEWPORT = { width: 1440, height: 900 };
const WEBP_QUALITY = 0.85;
const LANGUAGES = [
  { code: "es", locale: "es-ES" },
  { code: "en", locale: "en-US" },
];
const THEMES = ["dark", "light"];

function freePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolvePort(port));
    });
  });
}

async function waitForServer(url, child) {
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`Vite termino antes de servir (codigo ${child.exitCode}).`);
    try {
      const response = await fetch(url);
      if (response.ok) return;
    } catch {
      // Aun arrancando.
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`Vite no respondio en ${url}.`);
}

// Playwright solo guarda PNG o JPEG; el propio Chromium recodifica a WebP (~3 veces mas
// ligero que PNG, sin artefactos visibles en texto) para no pesar en el repo.
async function toWebp(browser, png) {
  const page = await browser.newPage();
  try {
    const dataUrl = await page.evaluate(async ({ base64, quality }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${base64}`;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      canvas.getContext("2d").drawImage(image, 0, 0);
      return canvas.toDataURL("image/webp", quality);
    }, { base64: png.toString("base64"), quality: WEBP_QUALITY });
    return Buffer.from(dataUrl.slice(dataUrl.indexOf(",") + 1), "base64");
  } finally {
    await page.close();
  }
}

async function main() {
  mkdirSync(outDir, { recursive: true });
  const port = await freePort();
  const baseUrl = `http://127.0.0.1:${port}`;
  const vite = spawn(
    process.execPath,
    [resolve(desktopRoot, "node_modules", "vite", "bin", "vite.js"), "--config", "e2e/vite.e2e.config.ts", "--host", "127.0.0.1", "--port", String(port), "--strictPort"],
    { cwd: desktopRoot, stdio: ["ignore", "ignore", "inherit"] },
  );
  const browser = await chromium.launch(process.env.NEXO_CAPTURE_CHROMIUM ? { executablePath: process.env.NEXO_CAPTURE_CHROMIUM } : {});
  try {
    await waitForServer(`${baseUrl}/mock.html`, vite);
    for (const language of LANGUAGES) {
      for (const theme of THEMES) {
        for (const scene of SCENES) {
          const context = await browser.newContext({
            viewport: VIEWPORT,
            deviceScaleFactor: 1,
            locale: language.locale,
            colorScheme: theme,
            reducedMotion: "reduce",
            timezoneId: "UTC",
          });
          const page = await context.newPage();
          // Mismo mecanismo que los E2E (e2e/flows.spec.ts): el tema se fija en las preferencias.
          await page.addInitScript((mode) => {
            localStorage.setItem("nexo.desktop.prefs.v1", JSON.stringify({ themeMode: mode }));
          }, theme);
          await page.goto(`${baseUrl}/mock.html`, { waitUntil: "networkidle" });
          await page.evaluate(() => document.fonts.ready);
          await scene.prepare(page);
          await page.waitForTimeout(600);
          const file = resolve(outDir, `${scene.name}-${language.code}-${theme}.webp`);
          writeFileSync(file, await toWebp(browser, await page.screenshot()));
          console.log(file);
          await context.close();
        }
      }
    }
  } finally {
    await browser.close();
    vite.kill();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
