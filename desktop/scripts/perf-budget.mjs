import { readFile, realpath, stat } from "node:fs/promises";
import { dirname, extname, isAbsolute, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { JSDOM } from "jsdom";
import ts from "typescript";

// Gzip por archivo, nivel 6 como el informe de Vite. Las fuentes y los mapas
// no forman parte del presupuesto inicial de JS/CSS.
// Referencia e375001 (08-10-2026): JS 236953 bytes gzip (768504 brutos),
// CSS 21148 bytes gzip (110217 brutos). Margen: 29,65 % JS y 35,58 % CSS.
// Los límites son fijos: medir un build nuevo nunca los incrementa.
export const DEFAULT_BUDGETS = Object.freeze({
  jsGzipBytes: 300 * 1024,
  cssGzipBytes: 28 * 1024,
});

const scriptPath = fileURLToPath(import.meta.url);
export const DEFAULT_DIST_DIR = resolve(dirname(scriptPath), "../dist");

function insideDirectory(directory, path) {
  const distance = relative(directory, path);
  return distance !== ".." && !distance.startsWith(`..${sep}`) && !isAbsolute(distance);
}

function resolveAsset(reference, importer, directory) {
  const resource = reference.trim();
  if (!resource || /^[a-z][a-z\d+.-]*:/i.test(resource) || resource.startsWith("//")) {
    throw new Error(`Recurso inicial no local: ${reference}`);
  }
  const pathname = decodeURIComponent(resource.split(/[?#]/, 1)[0]).replaceAll("\\", "/");
  if (!pathname) throw new Error(`Ruta de recurso inicial vacía: ${reference}`);
  const path = pathname.startsWith("/")
    ? resolve(directory, `.${pathname}`)
    : resolve(dirname(importer), pathname);
  if (!insideDirectory(directory, path)) {
    throw new Error(`El recurso inicial sale de dist/: ${reference}`);
  }
  return path;
}

function staticJsImports(path, text) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, false, ts.ScriptKind.JS);
  if (source.parseDiagnostics.length > 0) {
    throw new Error(`No se puede analizar el JS inicial: ${path}`);
  }
  return source.statements.flatMap((statement) => {
    if (!ts.isImportDeclaration(statement) && !ts.isExportDeclaration(statement)) return [];
    const module = statement.moduleSpecifier;
    return module && ts.isStringLiteral(module) ? [module.text] : [];
  });
}

function staticCssImports(text) {
  // Vite integra los @import de origen. También cubrimos los @import que
  // pudieran conservarse en su CSS emitido, sin incluir url() de fuentes.
  const css = text.replace(/\/\*[\s\S]*?\*\//g, "");
  const imports = /@import\s+(?:url\(\s*(?:"([^"]+)"|'([^']+)'|([^)'"\s]+))\s*\)|"([^"]+)"|'([^']+)')/gi;
  const matches = Array.from(css.matchAll(imports));
  if (matches.length !== Array.from(css.matchAll(/@import\b/gi)).length) {
    throw new Error("Un @import del CSS inicial no se puede medir con seguridad.");
  }
  return matches.map((match) => match.slice(1).find((value) => value !== undefined));
}

/** Mide exclusivamente los recursos JS/CSS que carga inicialmente index.html. */
export async function measureInitialBundle(distDir = DEFAULT_DIST_DIR) {
  let directory;
  let html;
  try {
    directory = await realpath(resolve(distDir));
    html = await readFile(resolve(directory, "index.html"), "utf8");
  } catch (error) {
    throw new Error("Falta dist/index.html; ejecuta primero npm run build:renderer.", { cause: error });
  }

  const indexPath = resolve(directory, "index.html");
  const dom = new JSDOM(html);
  const roots = [];
  for (const element of dom.window.document.querySelectorAll("script[src], link[href]")) {
    if (element.tagName === "SCRIPT") {
      roots.push(element.getAttribute("src"));
      continue;
    }
    const relations = (element.getAttribute("rel") ?? "").toLowerCase().split(/\s+/);
    const preloadType = (element.getAttribute("as") ?? "").toLowerCase();
    if (
      relations.includes("stylesheet") ||
      relations.includes("modulepreload") ||
      (relations.includes("preload") && ["script", "style"].includes(preloadType))
    ) {
      roots.push(element.getAttribute("href"));
    }
  }
  dom.window.close();

  const pending = roots.map((reference) => resolveAsset(reference, indexPath, directory));
  const seen = new Set();
  const files = [];
  for (let cursor = 0; cursor < pending.length; cursor += 1) {
    const requestedPath = pending[cursor];
    let path;
    let content;
    try {
      path = await realpath(requestedPath);
      if (!insideDirectory(directory, path)) {
        throw new Error(`El recurso inicial sale de dist/: ${requestedPath}`);
      }
      if (seen.has(path)) continue;
      if (!(await stat(path)).isFile()) throw new Error("El recurso no es un archivo.");
      content = await readFile(path);
    } catch (error) {
      throw new Error(`No se puede leer el recurso inicial: ${requestedPath}`, { cause: error });
    }
    seen.add(path);

    const extension = extname(path).toLowerCase();
    const type = extension === ".css" ? "css" : [".js", ".mjs", ".cjs"].includes(extension) ? "js" : null;
    if (type === null) throw new Error(`Recurso inicial JS/CSS de tipo desconocido: ${path}`);
    files.push({
      path: relative(directory, path).split(sep).join("/"),
      type,
      rawBytes: content.byteLength,
      gzipBytes: gzipSync(content, { level: 6 }).byteLength,
    });

    const references = type === "js"
      ? staticJsImports(path, content.toString("utf8"))
      : staticCssImports(content.toString("utf8"));
    for (const reference of references) pending.push(resolveAsset(reference, path, directory));
  }

  files.sort((left, right) => left.path < right.path ? -1 : left.path > right.path ? 1 : 0);
  const jsFiles = files.filter((file) => file.type === "js");
  if (jsFiles.length === 0 || jsFiles.every((file) => file.rawBytes === 0)) {
    throw new Error("El build no contiene JS inicial; el presupuesto no puede validarse.");
  }
  return {
    distDir: directory,
    files,
    jsGzipBytes: jsFiles.reduce((total, file) => total + file.gzipBytes, 0),
    cssGzipBytes: files.filter((file) => file.type === "css").reduce((total, file) => total + file.gzipBytes, 0),
  };
}

export function assertBundleBudget(measurement, budgets = DEFAULT_BUDGETS) {
  const failures = [];
  for (const [type, key] of [["JS", "jsGzipBytes"], ["CSS", "cssGzipBytes"]]) {
    if (!Number.isFinite(budgets[key]) || budgets[key] < 0) {
      throw new Error(`Presupuesto ${type} inválido: ${budgets[key]}`);
    }
    if (measurement[key] > budgets[key]) {
      failures.push(`${type}: ${measurement[key]} bytes gzip > ${budgets[key]} bytes permitidos`);
    }
  }
  if (failures.length > 0) throw new Error(`Presupuesto inicial excedido: ${failures.join("; ")}`);
}

async function runCli() {
  try {
    if (process.argv.length > 3) throw new Error("Uso: node scripts/perf-budget.mjs [directorio-dist]");
    const measurement = await measureInitialBundle(process.argv[2] ?? DEFAULT_DIST_DIR);
    console.log("Bundle inicial: gzip nivel 6, suma por archivo.");
    for (const file of measurement.files) {
      console.log(`${file.path}: ${file.rawBytes} bytes; ${file.gzipBytes} bytes gzip`);
    }
    console.log(`JS inicial: ${measurement.jsGzipBytes} bytes gzip / ${DEFAULT_BUDGETS.jsGzipBytes} bytes de presupuesto`);
    console.log(`CSS inicial: ${measurement.cssGzipBytes} bytes gzip / ${DEFAULT_BUDGETS.cssGzipBytes} bytes de presupuesto`);
    assertBundleBudget(measurement);
    console.log("Presupuestos de rendimiento: OK.");
  } catch (error) {
    console.error(`Error de presupuesto: ${error instanceof Error ? error.message : String(error)}`);
    process.exitCode = 1;
  }
}

if (process.argv[1] && resolve(process.argv[1]) === scriptPath) await runCli();
