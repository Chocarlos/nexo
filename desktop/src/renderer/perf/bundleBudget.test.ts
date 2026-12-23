// @vitest-environment node
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { afterEach, describe, expect, it } from "vitest";

interface BundleMeasurement {
  files: Array<{ path: string; type: "js" | "css"; rawBytes: number; gzipBytes: number }>;
  jsGzipBytes: number;
  cssGzipBytes: number;
}

interface BundleBudgetModule {
  DEFAULT_BUDGETS: { jsGzipBytes: number; cssGzipBytes: number };
  measureInitialBundle: (distDir: string) => Promise<BundleMeasurement>;
  assertBundleBudget: (measurement: BundleMeasurement, budgets: { jsGzipBytes: number; cssGzipBytes: number }) => void;
}

const scriptUrl = new URL("../../../scripts/perf-budget.mjs", import.meta.url);
const { DEFAULT_BUDGETS, measureInitialBundle, assertBundleBudget } = await import(/* @vite-ignore */ scriptUrl.href) as BundleBudgetModule;
const fixtures: string[] = [];

async function fixture(files: Record<string, string>): Promise<string> {
  const directory = await mkdtemp(join(tmpdir(), "nexo-perf-budget-"));
  fixtures.push(directory);
  for (const [path, content] of Object.entries(files)) {
    const target = join(directory, path);
    await mkdir(dirname(target), { recursive: true });
    await writeFile(target, content, "utf8");
  }
  return directory;
}

afterEach(async () => {
  await Promise.all(fixtures.splice(0).map((directory) => rm(directory, { recursive: true, force: true })));
});

describe("presupuesto del bundle inicial", () => {
  it("mide imports y reexports estáticos transitivos, deduplica y excluye chunks dinámicos y mapas", async () => {
    const files = {
      "assets/index.js": 'import "./shared.js"; export { value } from "./export.js"; import("./lazy.js"); const label = `import "./falso.js"`;',
      "assets/shared.js": 'import "./deep.js"; export const shared = 1;',
      "assets/export.js": 'export { value } from "./deep.js";',
      "assets/deep.js": "export const value = 42;",
      "assets/index.css": "body{color:blue}",
    };
    // lazy.js y falso.js se omiten a propósito: no son cargas iniciales.
    const directory = await fixture({
      "index.html": '<script type="module" src="./assets/index.js"></script><link rel="modulepreload" href="./assets/shared.js"><link rel="preload" as="script" href="./assets/deep.js"><link rel="stylesheet" href="./assets/index.css"><link rel="preload" as="font" href="./assets/font.woff2">',
      ...files,
      "assets/index.js.map": "x".repeat(10_000),
    });
    const measurement = await measureInitialBundle(directory);
    expect(measurement.files.map((file) => file.path)).toEqual(Object.keys(files).sort());
    expect(measurement.jsGzipBytes).toBe(
      Object.entries(files).filter(([path]) => path.endsWith(".js"))
        .reduce((total, [, content]) => total + gzipSync(content, { level: 6 }).byteLength, 0),
    );
    expect(measurement.cssGzipBytes).toBe(gzipSync(files["assets/index.css"], { level: 6 }).byteLength);
  });

  it("resuelve rutas de raíz, espacios codificados y queries, y sigue @import CSS", async () => {
    const directory = await fixture({
      "index.html": '<script src="/assets/main%20bundle.js?v=1#entry"></script><link rel="stylesheet" href="./assets/base.css">',
      "assets/main bundle.js": 'import "./shared.js?v=2";',
      "assets/shared.js": "export const value = 1;",
      "assets/base.css": '@import url("./extra.css") layer(extra); @font-face{src:url("./font.woff2")}',
      "assets/extra.css": "p{margin:0}",
    });
    expect((await measureInitialBundle(directory)).files.map((file) => file.path)).toEqual([
      "assets/base.css", "assets/extra.css", "assets/main bundle.js", "assets/shared.js",
    ]);
  });

  it("acepta exactamente el límite y falla un byte por debajo en JS y CSS", async () => {
    const directory = await fixture({
      "index.html": '<script src="./main.js"></script><link rel="stylesheet" href="./main.css">',
      "main.js": "console.log(1);",
      "main.css": "body{margin:0}",
    });
    const measurement = await measureInitialBundle(directory);
    const exactBudget = { jsGzipBytes: measurement.jsGzipBytes, cssGzipBytes: measurement.cssGzipBytes };
    expect(() => assertBundleBudget(measurement, exactBudget)).not.toThrow();
    expect(() => assertBundleBudget(measurement, { ...exactBudget, jsGzipBytes: measurement.jsGzipBytes - 1 }))
      .toThrow(/JS: .*bytes gzip/);
    expect(() => assertBundleBudget(measurement, { ...exactBudget, cssGzipBytes: measurement.cssGzipBytes - 1 }))
      .toThrow(/CSS: .*bytes gzip/);
  });

  it("falla si no hay index.html o no se carga JS inicial", async () => {
    const missingIndex = await fixture({ "main.js": "console.log(1);" });
    await expect(measureInitialBundle(missingIndex)).rejects.toThrow(/Falta dist\/index.html/);
    const noJs = await fixture({ "index.html": '<link rel="stylesheet" href="./main.css">', "main.css": "body{}" });
    await expect(measureInitialBundle(noJs)).rejects.toThrow(/no contiene JS inicial/);
    const emptyJs = await fixture({ "index.html": '<script src="./main.js"></script>', "main.js": "" });
    await expect(measureInitialBundle(emptyJs)).rejects.toThrow(/no contiene JS inicial/);
  });

  it("falla si falta un import estático o un recurso preloaded", async () => {
    const missingImport = await fixture({
      "index.html": '<script src="./main.js"></script>', "main.js": 'import "./missing.js";',
    });
    await expect(measureInitialBundle(missingImport)).rejects.toThrow(/No se puede leer el recurso inicial/);
    const missingPreload = await fixture({
      "index.html": '<script src="./main.js"></script><link rel="modulepreload" href="./missing.js">',
      "main.js": "console.log(1);",
    });
    await expect(measureInitialBundle(missingPreload)).rejects.toThrow(/No se puede leer el recurso inicial/);
  });

  it.each(["../outside.js", "https://example.test/main.js", "//example.test/main.js"])(
    "rechaza el recurso que no puede medir localmente: %s", async (reference) => {
      const directory = await fixture({ "index.html": `<script src="${reference}"></script>` });
      await expect(measureInitialBundle(directory)).rejects.toThrow(/sale de dist|no local/);
    },
  );

  it("el CLI funciona desde otro cwd y devuelve error cuando el build está incompleto", async () => {
    const directory = await fixture({ "index.html": '<script src="./main.js"></script>', "main.js": "console.log(1);" });
    const success = spawnSync(process.execPath, [fileURLToPath(scriptUrl), directory], { cwd: directory, encoding: "utf8" });
    expect(success.status, success.stderr).toBe(0);
    expect(success.stdout).toMatch(/JS inicial: \d+ bytes gzip/);
    expect(success.stdout).toContain("Presupuestos de rendimiento: OK.");
    const failure = spawnSync(process.execPath, [fileURLToPath(scriptUrl), join(directory, "missing")], { cwd: directory, encoding: "utf8" });
    expect(failure.status).toBe(1);
    expect(failure.stderr).toContain("ejecuta primero npm run build:renderer");
  }, 60_000);

  it.each(["js", "css"] as const)("el CLI devuelve código 1 al superar el presupuesto fijo de %s", async (type) => {
    const budget = type === "js" ? DEFAULT_BUDGETS.jsGzipBytes : DEFAULT_BUDGETS.cssGzipBytes;
    // Datos deterministas poco compresibles: repetir texto no superaría gzip.
    const bytes = Buffer.alloc(budget * 2);
    let seed = 0x12345678;
    for (let index = 0; index < bytes.length; index += 1) {
      seed ^= seed << 13;
      seed ^= seed >>> 17;
      seed ^= seed << 5;
      bytes[index] = seed & 0xff;
    }
    const payload = bytes.toString("base64");
    const content = type === "js" ? `const payload = "${payload}";` : `.fixture{--payload:"${payload}"}`;
    expect(gzipSync(content, { level: 6 }).byteLength).toBeGreaterThan(budget);
    const directory = await fixture({
      "index.html": '<script src="./main.js"></script><link rel="stylesheet" href="./main.css">',
      "main.js": type === "js" ? content : "console.log(1);",
      "main.css": type === "css" ? content : "body{margin:0}",
    });
    const result = spawnSync(process.execPath, [fileURLToPath(scriptUrl), directory], { cwd: directory, encoding: "utf8" });
    expect(result.status, result.stderr).toBe(1);
    expect(result.stderr).toMatch(new RegExp(`Presupuesto inicial excedido: ${type.toUpperCase()}: \\d+ bytes gzip > ${budget} bytes permitidos`));
    expect(result.stdout).not.toContain("Presupuestos de rendimiento: OK.");
  }, 60_000);
});
