// Native packaged-renderer QA. No mock, modified ASAR, or production debug mode.
// Node 24 + desktop npm dependencies; run with --help for the invocation.
import assert from "node:assert/strict";
import { spawn, execFile } from "node:child_process";
import { promisify } from "node:util";
import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { access, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { performance } from "node:perf_hooks";
import { readFile } from "node:fs/promises";
import { budgetFailures, sampleProcessMemory } from "./desktop_qa_metrics.mjs";
import { resolveContrastIncomplete } from "./desktop_qa_contrast.mjs";
import { checkMatrix } from "./desktop_qa_matrix.mjs";
import { checkOla4 } from "./desktop_qa_ola4.mjs";
import { startQaModel } from "./desktop_qa_model.mjs";
import { checkIsolation } from "./desktop_qa_isolation.mjs";
import { prepareVisibleLoopFixture, checkVisibleLoops } from "./desktop_qa_visible_loops.mjs";
import { prepareMcpFixture, checkExternalMcp } from "./desktop_qa_mcp.mjs";
import { observeQaEvents, checkRuntimeViews, checkAttachments, checkMission, checkConversationDelete } from "./desktop_qa_scenarios.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
if (args.includes("--help")) {
  console.log("node scripts/qa_desktop_renderer.mjs --exe <packaged-executable> [--out <new-directory>] [--budgets <json-file>] [--history 10000] [--python <interpreter>]");
  console.log("Runs a real packaged renderer with a temporary, offline profile. Preserves QA output for inspection.");
  console.log("The temporary profile is removed after a passing run; it is kept when the run fails or with --keep-profile on.");
  console.log("Optional --fixture-model on uses a deterministic loopback Ollama-wire server, not model inference.");
  console.log("Optional --project on [--save-approval on] tests a separate synthetic project; --python selects the QA interpreter.");
  console.log("Optional --runtime-views on, --attachments on or --mission on require --project on; the latter two also require --fixture-model on.");
  console.log("Optional --delete on (requires --fixture-model on and --ola4 on) deletes conversations that are open, running or slow to stop.");
  console.log("Optional --isolation on requires --project on; checks sandbox settings, explicit host opt-in and persistence across a native restart.");
  console.log("Optional --visible-loops on requires --project on --fixture-model on; runs real search/read with Ollama-wire tool calls (no inference).");
  console.log("Optional --external-mcp on requires --project on; runs a local stdio fixture through host commands, approval, replay and disconnect.");
  console.log("Optional --matrix on requires --project on; walks every rail surface at 6 widths x light/dark x es/en with axe, measured contrast and screenshots (run it last: it changes theme and language).");
  process.exit(0);
}
const options = {};
for (let i = 0; i < args.length; i += 2) {
  assert(["--exe", "--out", "--budgets", "--history", "--python", "--fixture-model", "--project", "--save-approval", "--runtime-views", "--attachments", "--mission", "--ola4", "--delete", "--isolation", "--external-mcp", "--visible-loops", "--matrix", "--keep-profile"].includes(args[i]) && args[i + 1] && !args[i + 1].startsWith("--"), "Invalid arguments; use --help");
  assert(!(args[i] in options), "Duplicate argument");
  options[args[i]] = args[i + 1];
}
assert(options["--exe"], "--exe is required; use --help");
const executable = path.resolve(options["--exe"]);
await access(executable);
const requireDesktop = createRequire(path.join(root, "desktop/package.json"));
const { chromium, expect } = requireDesktop("@playwright/test");
const AxeBuilder = requireDesktop("@axe-core/playwright").default;
const budgets = options["--budgets"] ? JSON.parse(await readFile(path.resolve(options["--budgets"]), "utf8")) : null;
assert(!options["--history"] || options["--history"] === "10000", "Only --history 10000 is supported");
assert(!(options["--history"] && options["--project"]), "Use separate profiles for history and project probes");
assert(!options["--project"] || options["--project"] === "on", "Use --project on");
assert(!options["--keep-profile"] || options["--keep-profile"] === "on", "Use --keep-profile on");
assert(!options["--save-approval"] || (options["--save-approval"] === "on" && options["--project"] === "on"), "--save-approval on requires --project on");
for (const key of ["--runtime-views", "--attachments", "--mission", "--ola4", "--isolation", "--external-mcp", "--matrix"]) {
  assert(!options[key] || (options[key] === "on" && options["--project"] === "on"), `${key} on requires --project on`);
}
assert(!(options["--attachments"] || options["--mission"]) || options["--fixture-model"] === "on", "Attachment/mission scenarios require --fixture-model on");
// El sondeo base de --fixture-model sin --ola4 espera una peticion en streaming que el runtime actual ya no hace.
assert(!options["--delete"] || (options["--delete"] === "on" && options["--fixture-model"] === "on" && options["--ola4"] === "on"), "--delete on requires --fixture-model on and --ola4 on");
assert(!options["--visible-loops"] || (options["--visible-loops"] === "on" && options["--project"] === "on" && options["--fixture-model"] === "on"), "--visible-loops on requires --project on --fixture-model on");
// Solo con las opciones ya validadas se crean los temporales: un uso invalido no deja basura ni un --out a medias.
const output = options["--out"] ? path.resolve(options["--out"]) : await mkdtemp(path.join(os.tmpdir(), "nexo-renderer-qa-"));
if (options["--out"]) await mkdir(output); // Refuse to overwrite a previous run.
const profile = await mkdtemp(path.join(os.tmpdir(), "nexo-renderer-profile-"));
const env = {
  ...process.env,
  APPDATA: path.join(profile, "roaming"), LOCALAPPDATA: path.join(profile, "local"),
  NEXO_DATA_HOME: path.join(profile, "data"), NEXO_DATA_DIR: path.join(profile, "data"),
  NEXO_LICENSE_FILE: path.join(profile, "license.json"),
  NEXO_MODEL_PRIVACY_MODE: "local_first", NEXO_ALLOW_CLOUD_FALLBACK: "0", NEXO_ASK_BEFORE_CLOUD: "1",
};
for (const key of ["ELECTRON_RUN_AS_NODE", "NODE_OPTIONS", "NEXO_DESKTOP_SMOKE", "NEXO_RENDERER_URL"]) delete env[key];
// This scenario owns a fresh temporary profile; inherited sandbox overrides
// would hide persistence bugs by taking precedence again after the restart.
if (options["--isolation"]) for (const key of Object.keys(env)) {
  if (key.startsWith("NEXO_SANDBOX_") || key.startsWith("CHATBOT_SANDBOX_")) delete env[key];
}
if (options["--external-mcp"]) delete env.NEXO_MCP_CONFIG;
for (const name of ["roaming", "local", "data"]) await mkdir(path.join(profile, name));
await writeFile(path.join(profile, ".nexo-qa-profile"), "native-renderer\n");
const report = { timestamp: new Date().toISOString(), platform: process.platform, arch: process.arch, checks: [], pageErrors: [], screenshots: [], accessibility: [], measurements: {} };
// Hora de pared de cada comprobacion: permite situar un hueco o un proceso hijo (p. ej. wsl.exe) dentro del recorrido.
report.checkTimes = [];
{
  const pushCheck = report.checks.push.bind(report.checks);
  report.checks.push = (...items) => {
    for (const item of items) report.checkTimes.push({ at: new Date().toISOString(), check: String(item).slice(0, 90) });
    return pushCheck(...items);
  };
}
report.scenarios = { project: !!options["--project"], saveApproval: !!options["--save-approval"], modelFixture: !!options["--fixture-model"], largeHistory: !!options["--history"] };
Object.assign(report.scenarios, { runtimeViews: !!options["--runtime-views"], attachments: !!options["--attachments"], mission: !!options["--mission"], conversationDelete: !!options["--delete"] });
report.scenarios.isolation = !!options["--isolation"];
report.scenarios.externalMcp = !!options["--external-mcp"];
report.scenarios.visibleLoops = !!options["--visible-loops"];
report.scenarios.matrix = !!options["--matrix"];
let child, browser, page;
let childError;
let log = "";
let launchedAt;
let modelFixture;

async function auditAccessibility(surface) {
  const settledVisuals = await page.evaluate(async () => {
    await document.fonts.ready;
    const started = performance.now();
    let finiteAnimationsObserved = 0;
    const active = () => document.getAnimations().filter((animation) =>
      animation.playState === "running" && Number.isFinite(animation.effect?.getComputedTiming().endTime));
    for (;;) {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const animations = active();
      if (!animations.length) return { waitMs: Math.round(performance.now() - started), finiteAnimationsObserved };
      finiteAnimationsObserved += animations.length;
      const remaining = 5000 - (performance.now() - started);
      if (remaining <= 0) throw new Error("Finite UI animations did not settle before accessibility audit");
      await Promise.race([Promise.allSettled(animations.map((animation) => animation.finished)),
        new Promise((_, reject) => setTimeout(() => reject(new Error("UI animation deadline")), remaining))]);
    }
  });
  // Electron/CDP cannot create the aggregation tab. Official legacy mode runs
  // the same rules in the existing document; reject frames it could omit.
  assert.equal(page.frames().length, 1, "Legacy axe needs explicit frame coverage");
  const result = await new AxeBuilder({ page }).setLegacyMode().withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  const incompleteNodes = result.incomplete.map(({ id, nodes }) => ({ id,
    nodes: nodes.map(({ target, failureSummary }) => ({ target, failureSummary })) }));
  report.accessibility.push({ surface, settledVisuals, violations: result.violations.map(({ id, impact, help, nodes }) => ({ id, impact, help,
    nodes: nodes.map(({ target, failureSummary }) => ({ target, failureSummary })) })),
    incompleteRules: result.incomplete.map(({ id }) => id),
    incompleteNodes,
    // axe cannot decide overlapped/gradient backgrounds; the measured ratio turns those unknowns into evidence.
    contrastResolutions: await resolveContrastIncomplete(page, incompleteNodes) });
}

async function hashFile(file) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}
async function screenshot(page, name) {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(output, name), animations: "disabled" });
  report.screenshots.push({ name, sha256: await hashFile(path.join(output, name)) });
}
async function sidecarReady(page) {
  await page.evaluate(() => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Sidecar ready deadline")), 60_000);
    let off = () => {};
    off = window.nexo.onSidecarState((state, reason) => {
      if (state === "ready" || state === "down" || state === "incompatible") {
        clearTimeout(timer); off();
        if (state === "ready") resolve(state);
        else reject(new Error(`${state}: ${reason}`));
      }
    });
  }));
}

async function launchNative() {
  const server = net.createServer();
  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve); });
  const port = server.address().port;
  await new Promise((resolve) => server.close(resolve));
  childError = undefined;
  launchedAt = performance.now();
  child = spawn(executable, [`--user-data-dir=${profile}`, "--remote-debugging-address=127.0.0.1", `--remote-debugging-port=${port}`], {
    cwd: path.dirname(executable), env, windowsHide: true, stdio: ["ignore", "pipe", "pipe"],
  });
  child.once("error", (error) => { childError = error; });
  for (const stream of [child.stdout, child.stderr]) stream.on("data", (data) => { log = (log + data.toString()).slice(-30_000); });
  let endpoint;
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (childError) throw childError;
    assert(child.exitCode === null, `Electron exited ${child.exitCode}`);
    try {
      const response = await fetch(`http://127.0.0.1:${port}/json/version`, { signal: AbortSignal.timeout(1000) });
      endpoint = (await response.json()).webSocketDebuggerUrl;
      if (endpoint) break;
    } catch { /* The debug listener is still starting. */ }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  assert(endpoint, "No renderer CDP endpoint within 30 seconds");
  browser = await chromium.connectOverCDP(endpoint);
  const context = browser.contexts()[0];
  page = context.pages()[0] ?? await context.waitForEvent("page", { timeout: 15_000 });
  page.on("pageerror", (error) => report.pageErrors.push(error.message));
  await page.waitForLoadState("domcontentloaded");
  assert(page.url().startsWith("file:") && page.url().includes("app.asar/dist/index.html"), "Expected the packaged renderer");
}

async function closeNative() {
  await page.close();
  await Promise.race([
    new Promise((resolve, reject) => { if (child.exitCode !== null) resolve(); else child.once("exit", resolve); child.once("error", reject); }),
    new Promise((_, reject) => setTimeout(() => reject(new Error("Native shutdown deadline")), 15_000).unref()),
  ]);
  assert.equal(child.exitCode, 0, "Native app did not close cleanly");
  assert(!log.includes("enviando SIGTERM"), "Sidecar required forced termination");
}

async function restartNative() {
  const previousPid = child.pid;
  await closeNative();
  await browser.close();
  await launchNative();
  await sidecarReady(page);
  await observeQaEvents(page);
  assert.notEqual(child.pid, previousPid, "Expected a fresh native process");
  return { page, previousPid, pid: child.pid };
}

try {
  if (options["--project"]) {
    const { stdout } = await promisify(execFile)(options["--python"] ?? "python",
      [path.join(root, "scripts/seed_desktop_qa.py"), "--profile", profile, "--scenario", options["--ola4"] ? "ola4" : "project"],
      { env: { ...env, PYTHONPATH: root }, timeout: 30_000, windowsHide: true });
    report.projectFixture = JSON.parse(stdout);
    env.NEXO_GRAPH_ENABLED = "1";
    if (report.projectFixture.ola4) Object.assign(env, report.projectFixture.ola4.environment);
    if (options["--visible-loops"]) report.reactFixture = await prepareVisibleLoopFixture(report.projectFixture.project);
    if (options["--external-mcp"]) report.mcpFixture = await prepareMcpFixture(profile, report.projectFixture.project);
  }
  if (options["--fixture-model"]) {
    assert.equal(options["--fixture-model"], "on");
    modelFixture = await startQaModel({ tools: !!options["--visible-loops"] });
    const local = { provider: "ollama", model: "qa-local:latest", enabled: true, max_context_tokens: 8192, max_output_tokens: 1024 };
    const modelFile = path.join(profile, "qa-models.json");
    await writeFile(modelFile, JSON.stringify({ model_selection: { mode: "auto", default_backend: "local_default", fallback_order: ["local_default"] },
      local_default: local, local_fast: local, cloud_fallback: { ...local, enabled: false } }));
    env.NEXO_MODELS_FILE = modelFile;
    env.OLLAMA_BASE_URL = modelFixture.baseUrl;
  }
  if (options["--history"]) {
    const { stdout } = await promisify(execFile)(options["--python"] ?? "python",
      [path.join(root, "scripts/seed_desktop_qa.py"), "--profile", profile],
      { env: { ...env, PYTHONPATH: root }, timeout: 30_000, windowsHide: true });
    report.historyFixture = JSON.parse(stdout);
    assert.equal(report.historyFixture.messages, 10000);
    assert.equal(report.historyFixture.restoredMessages, 10000, "Product history cannot restore 10000 messages (NEXO-mqp.1); renderer-only benchmarks do not prove this flow");
    assert(report.historyFixture.contextMessages <= 80, "Model context must stay bounded; history is a separate product transcript");
  }
  report.executableSha256 = await hashFile(executable);
  const resources = path.resolve(path.dirname(executable), process.platform === "darwin" ? "../Resources" : "resources");
  report.packagedPayload = {
    asarSha256: await hashFile(path.join(resources, "app.asar")),
    sidecarSha256: await hashFile(path.join(resources, "bin", process.platform === "win32" ? "nexo-bridge.exe" : "nexo-bridge")),
  };
  await launchNative();
  report.userAgent = await page.evaluate(() => navigator.userAgent);
  await expect(page.locator("#prompt-home")).toBeVisible({ timeout: 30_000 });
  report.measurements.rendererVisibleMs = Math.round(performance.now() - launchedAt);
  await sidecarReady(page);
  await observeQaEvents(page);
  report.measurements.readyObservedMs = Math.round(performance.now() - launchedAt);
  report.readySeconds = report.measurements.readyObservedMs / 1000;
  if (options["--history"]) {
    // A catalog with persisted conversation history is not a first run: the wizard must stay closed.
    await expect(page.locator("nav.side-list").getByText("QA historial 10000", { exact: true })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole("dialog", { name: "Asistente de primer arranque" })).toHaveCount(0);
  } else {
    await expect(page.getByRole("dialog", { name: "Asistente de primer arranque" })).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Saltar el asistente", exact: true }).click();
  }
  await expect(page.locator("#prompt-home")).toBeEditable();
  report.measurements.uiUsableMs = Math.round(performance.now() - launchedAt);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert(child.exitCode === null, "App exited before memory snapshot");
  report.idleMemory = await sampleProcessMemory(child.pid);
  report.measurements.idleRssSumBytes = report.idleMemory.rssSumBytes;
  report.checks.push(options["--history"] ? "packaged renderer, native preload and real sidecar ready; first-run wizard stays closed for a catalog with history" : "packaged renderer, native preload and real sidecar ready; onboarding visible and dismissible");

  for (const [theme, label] of [["dark", "Oscuro"], ["light", "Claro"]]) {
    await page.locator("nav.rail").getByRole("button", { name: "Ajustes", exact: true }).click();
    await page.getByRole("radio", { name: label, exact: true }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await auditAccessibility(`appearance-${theme}`);
    if (theme === "light") await screenshot(page, "desktop-settings.png");
    await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
    await expect(page.locator("#prompt-home")).toBeVisible();
    await auditAccessibility(`home-${theme}`);
    await screenshot(page, `desktop-home-${theme}.png`);
  }
  report.checks.push("real appearance controls switch light/dark; native home and settings screenshots captured");

  if (options["--project"]) {
    await page.locator("nav.rail").getByRole("button", { name: "Grafo de código", exact: true }).click();
    await page.getByRole("button", { name: "Reconstruir", exact: true }).first().click({ timeout: 30_000 });
    const node = page.getByRole("option").filter({ has: page.locator(".ttl", { hasText: /^greeting\.py$/u }) });
    await expect(node).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("heading", { name: "Grafo de código", exact: true })).toBeVisible();
    await node.click();
    const impact = page.getByRole("region", { name: "Impacto calculado por el runtime", exact: true });
    await expect(impact).toContainText("consumer.py", { timeout: 15_000 });
    await page.getByRole("textbox", { name: "Pregunta al grafo", exact: true }).fill("quien depende de greeting.py");
    await page.getByRole("button", { name: "Preguntar", exact: true }).click();
    await expect(page.getByRole("button", { name: "Cerrar la respuesta", exact: true })).toBeVisible({ timeout: 15_000 });
    report.checks.push("real scoped QA project: native graph rebuild, node selection, backend impact includes consumer.py and graph.ask result visible");
    await screenshot(page, "desktop-graph.png");
    await auditAccessibility("graph-light");
    if (options["--save-approval"]) {
      await page.getByRole("button", { name: "Abrir archivo", exact: true }).click();
      const viewer = page.getByRole("region", { name: "Editor de archivo", exact: true });
      const editor = viewer.getByRole("textbox", { name: "Contenido de greeting.py", exact: true });
      await expect(editor).toBeEditable({ timeout: 15_000 });
      const fixtureFile = path.join(report.projectFixture.project, "greeting.py");
      const original = await readFile(fixtureFile, "utf8");
      const edited = `${original.replace(/\r\n/gu, "\n")}# QA approved change\n`;
      const written = edited.replace(/\n/gu, os.EOL); // Python text writes use platform newlines.
      await editor.fill(edited);
      await viewer.getByRole("button", { name: "Guardar", exact: true }).click();
      const approval = viewer.getByRole("group", { name: "Guardar greeting.py necesita tu aprobación", exact: true });
      await expect(approval).toBeVisible({ timeout: 15_000 });
      assert.equal(await readFile(fixtureFile, "utf8"), original, "Write occurred before approval");
      await auditAccessibility("file-save-approval-light");
      await approval.getByRole("button", { name: "Cancelar", exact: true }).click();
      await expect(approval).toBeHidden();
      assert.equal(await readFile(fixtureFile, "utf8"), original, "Rejected save changed the file");
      await expect(editor).toHaveValue(edited);
      await viewer.getByRole("button", { name: "Guardar", exact: true }).click();
      await expect(approval).toBeVisible({ timeout: 15_000 });
      if (await approval.locator("input").count()) {
        const token = (await approval.innerText()).match(/Escribe (.+) para confirmar/u)?.[1];
        assert(token, "Strict approval token is not visible");
        await approval.locator("input").fill(token);
      }
      await approval.getByRole("button", { name: "Aprobar y guardar", exact: true }).click();
      await expect.poll(() => readFile(fixtureFile, "utf8"), { timeout: 15_000 }).toBe(written);
      await expect(approval).toBeHidden();
      report.checks.push("native file save awaits approval; cancel preserves bytes/draft; explicit approval writes the reviewed QA text with platform newlines");
      await page.getByRole("button", { name: "Cerrar archivo", exact: true }).click();
      await page.locator("nav.rail").getByRole("button", { name: "Grafo de código", exact: true }).click();
      await node.click({ timeout: 15_000 });
    }
    const contextTurnsBefore = await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.start").length);
    await page.getByRole("button", { name: "Usar como contexto", exact: true }).click();
    await expect(page.locator("textarea.cmp-input")).toHaveValue(/def greet\(\)/u, { timeout: 15_000 });
    assert.equal(await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.start").length), contextTurnsBefore, "Graph context unexpectedly sent a chat turn");
    report.checks.push("graph read_file reaches a reviewable composer draft through the real tool bridge without autosend");
    await page.locator("textarea.cmp-input").fill("");
  }

  if (options["--history"]) {
    const historyStartedAt = performance.now();
    await page.locator("nav.side-list").getByText("QA historial 10000", { exact: true }).click();
    const transcript = page.getByRole("log");
    await expect(transcript).toBeVisible();
    await expect(transcript.getByText("QA history message 09999", { exact: true })).toBeVisible({ timeout: 15_000 });
    report.measurements.history10000VisibleMs = Math.round(performance.now() - historyStartedAt);
    // Historial de producto paginado (history_view): 50 por pagina hasta el primer mensaje, sin subir el contexto.
    const counter = page.locator(".cv-history .meta").first();
    await expect(counter).toHaveText("50 de 10000 mensajes guardados", { timeout: 15_000 });
    const older = page.getByRole("button", { name: "Cargar anteriores", exact: true });
    const pagingStartedAt = performance.now();
    let pages = 1;
    while (await older.count() > 0) {
      assert(pages < 205, "History paging did not converge");
      await expect(older).toBeEnabled({ timeout: 20_000 });
      await older.click();
      pages += 1;
      await expect(counter).toHaveText(`${Math.min(10000, pages * 50)} de 10000 mensajes guardados`, { timeout: 20_000 });
    }
    report.measurements.history10000PagedMs = Math.round(performance.now() - pagingStartedAt);
    report.historyPages = pages;
    assert.equal(pages, 200);
    report.historyWindows = [];
    for (const position of ["start", "middle", "end"]) {
      await transcript.evaluate((element, position) => {
        element.scrollTop = position === "start" ? 0 : position === "end" ? element.scrollHeight : element.scrollHeight / 2;
        element.dispatchEvent(new Event("scroll"));
      }, position);
      if (position === "start") await expect(transcript.getByText("QA history message 00000", { exact: true })).toBeVisible();
      if (position === "end") await expect(transcript.getByText("QA history message 09999", { exact: true })).toBeVisible();
      if (position === "middle") await expect.poll(async () => Number(await transcript.locator(".cv-item[data-index]").first().getAttribute("data-index"))).toBeGreaterThan(100);
      const indices = await transcript.locator(".cv-item[data-index]").evaluateAll((rows) => rows.map((row) => Number(row.dataset.index)));
      assert(indices.length > 0 && indices.length < 80, `Unbounded native transcript rows at ${position}: ${indices.length}`);
      report.historyWindows.push({ position, mountedRows: indices.length, firstIndex: Math.min(...indices), lastIndex: Math.max(...indices) });
    }
    report.checks.push("10000 persisted synthetic messages paged through the real sidecar product transcript (200 pages of 50, bounded model context); native virtualizer bounded at start, middle and end");
    await auditAccessibility("history-10000-light");
  }

  await page.locator("nav.rail").getByRole("button", { name: "Diagnóstico", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Diagnóstico y sistema", exact: true })).toBeVisible();
  await expect(page.locator("section[aria-labelledby='dg-engine']")).toContainText("Compatible");
  await expect(page.locator("section[aria-labelledby='dg-engine']")).toContainText("0.7.0");
  await page.getByRole("button", { name: "Actualizar estado", exact: true }).click();
  await auditAccessibility("diagnostics-light");
  report.checks.push("diagnostics renders a compatible 0.7.0 handshake and accepts status refresh");

  await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
  await page.locator("#prompt-home").fill("/status");
  const coldEventsFrom = await page.evaluate(() => window.__nativeQa?.events.length ?? 0);
  const commandStartedAt = performance.now();
  // The shared composer uses Enter to accept a slash completion; click Send to dispatch.
  await page.locator("button.send:not(.stop)").click();
  await expect(page.getByText("Estado del sistema", { exact: false }).first()).toBeVisible({ timeout: 30_000 });
  report.measurements.localCommandVisibleMs = Math.round(performance.now() - commandStartedAt);
  // Eventos del puente durante el primer comando (con marcas de tiempo): un turno lento muestra aqui en que tramo se pierde.
  report.coldCommandEvents = await page.evaluate((from) => window.__nativeQa?.events.slice(from) ?? [], coldEventsFrom);
  report.localCommandLatencyNote = "Offline /status response visible; not model inference or first-token latency.";
  const previousRows = await page.locator(".cv-item").count();
  await page.locator("textarea.cmp-input").fill("/status");
  const warmCommandAt = performance.now();
  await page.locator("button.send:not(.stop)").click();
  await expect.poll(() => page.locator(".cv-item").count(), { timeout: 10_000 }).toBeGreaterThanOrEqual(previousRows + 2);
  await expect(page.locator(".cv-item").last()).not.toHaveText("");
  report.measurements.warmLocalCommandVisibleMs = Math.round(performance.now() - warmCommandAt);
  if (modelFixture) {
    await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 15_000 });
    // El grafo puede dejar seleccionado Autonomo. Esta sonda mide el chat;
    // las misiones tienen un recorrido separado con su propio conductor.
    await page.getByRole("button", { name: /^Modo de trabajo:/u }).click();
    await page.getByRole("menuitemradio", { name: /^Automático/u }).click();
    await page.locator("textarea.cmp-input").fill("Hola, responde un saludo breve.");
    const modelStartedAt = performance.now();
    const requestsBeforeChat = modelFixture.stats.requests.length;
    await page.locator("button.send:not(.stop)").click();
    if (options["--ola4"] || options["--visible-loops"]) {
      await expect.poll(() => modelFixture.stats.requests.length, { timeout: 30_000 }).toBeGreaterThan(requestsBeforeChat);
      await expect(page.getByText("QA_STREAM_BEGIN respuesta local controlada.", { exact: true }).last()).toBeVisible({ timeout: 30_000 });
      report.fixtureModel = { note: "Deterministic loopback fixture; current agentic runtime returns its final response without a streaming generation request. No real inference performance claim.", requests: modelFixture.stats.requests };
      report.checks.push("local model response traverses actual runtime, Ollama adapter, bridge and native UI");
    } else {
    await expect.poll(() => modelFixture.stats.streamRequests, { timeout: 30_000 }).toBeGreaterThan(0);
    await expect(page.locator(".cv-item").last()).toContainText("QA_STREAM_BEGIN", { timeout: 30_000 });
    report.measurements.fixtureFirstVisibleMs = Math.round(performance.now() - modelStartedAt);
    assert(modelFixture.stats.streamRequests > 0, "Production adapter never requested streaming from the loopback fixture");
    report.fixtureModel = { note: "Deterministic loopback Ollama-wire server; measures production adapter/bridge/UI, NOT real model inference performance.",
      partialVisibleBeforeFixtureCompleted: modelFixture.stats.streamCompletedAt == null,
      firstChunkToVisibleMs: Math.round(performance.now() - modelFixture.stats.firstStreamSentAt) };
    assert(report.fixtureModel.partialVisibleBeforeFixtureCompleted, "UI only displayed the fixture response after streaming completed");
    await expect(page.getByText("QA_STREAM_BEGIN respuesta local controlada.", { exact: true }).last()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 15_000 });
    report.fixtureModel.requests = modelFixture.stats.requests;
    report.checks.push("loopback model fixture traverses real Ollama adapter, runtime, streaming bridge and visible native response");
    }
  }
  await auditAccessibility("conversation-status-light");
  report.checks.push("offline /status traverses composer, IPC, frozen sidecar and streamed renderer response");
  const scenario = { get page() { return page; }, expect, report, profile, modelFixture, audit: auditAccessibility, capture: (name) => screenshot(page, name) };
  if (options["--runtime-views"]) await checkRuntimeViews(scenario);
  if (options["--attachments"]) await checkAttachments(scenario);
  if (options["--mission"]) await checkMission(scenario);
  if (options["--ola4"]) await checkOla4(scenario);
  if (options["--delete"]) await checkConversationDelete(scenario);
  if (options["--visible-loops"]) await checkVisibleLoops(scenario);
  if (options["--external-mcp"]) await checkExternalMcp({ ...scenario, restart: restartNative });
  if (options["--isolation"]) await checkIsolation({ ...scenario, restart: restartNative });
  if (options["--matrix"]) await checkMatrix(scenario); // Last: it changes theme, language and viewport.
  assert.deepEqual(report.pageErrors, [], "Uncaught renderer errors");
  await closeNative();
  report.checks.push("closing the native window exits cleanly without forced sidecar termination at shutdown");
  const serious = report.accessibility.flatMap(({ surface, violations }) => violations
    .filter(({ impact }) => impact === "serious" || impact === "critical").map(({ id }) => `${surface}: ${id}`));
  report.accessibilityFailures = serious;
  const resolutions = report.accessibility.flatMap(({ surface, contrastResolutions = [] }) => contrastResolutions.map((item) => ({ surface, ...item })));
  const contrastFailures = resolutions.filter(({ status }) => status === "fail")
    .map(({ surface, target, ratio, required }) => `${surface}: ${JSON.stringify(target)} ${ratio}:1 < ${required}:1`);
  const otherIncomplete = {};
  for (const { incompleteRules } of report.accessibility) for (const id of incompleteRules.filter((rule) => rule !== "color-contrast")) otherIncomplete[id] = (otherIncomplete[id] ?? 0) + 1;
  report.accessibilitySummary = {
    surfaces: report.accessibility.length,
    contrastIncompleteNodes: resolutions.length,
    contrastMeasuredPass: resolutions.filter(({ status }) => status === "pass").length,
    contrastBorderline: resolutions.filter(({ status }) => status === "borderline").length,
    contrastMeasuredFail: contrastFailures.length,
    contrastUnresolved: resolutions.filter(({ status }) => status === "unresolved").length,
    otherIncompleteRules: otherIncomplete,
  };
  report.measurements.handshakeTimeouts = (log.match(/Timeout de handshake:/gu) ?? []).length;
  report.measurements.sidecarRetries = (log.match(/Reintentando el sidecar/gu) ?? []).length;
  report.budgets = budgets;
  report.budgetFailures = budgets ? budgetFailures(report.measurements, budgets) : [];
  report.budgetStatus = budgets ? (report.budgetFailures.length ? "failed" : "passed") : "not configured; measurements only";
  assert.deepEqual(serious, [], "Serious/critical native accessibility violations");
  assert.deepEqual(contrastFailures, [], "Measured WCAG AA contrast failures (axe incomplete nodes)");
  assert.deepEqual(report.budgetFailures, [], "Native performance budget exceeded");
  report.checks.push(`axe WCAG A/AA: no serious or critical violations on ${report.accessibility.length} audited native surfaces; ` +
    `${report.accessibilitySummary.contrastMeasuredPass} of ${report.accessibilitySummary.contrastIncompleteNodes} axe-incomplete contrast nodes measured >= AA, ` +
    `${report.accessibilitySummary.contrastBorderline} borderline (pixel estimate within 12% of AA), ${report.accessibilitySummary.contrastUnresolved} left unresolved (see contrastResolutions)`);
  report.result = "passed";
} catch (error) {
  report.result = "failed";
  report.error = String(error.stack ?? error);
  if (page && !page.isClosed()) report.recentEvents = await page.evaluate(() => window.__nativeQa?.events.slice(-100) ?? []).catch(() => []);
  if (page && !page.isClosed()) report.failureAlerts = await page.getByRole("alert").allTextContents().catch(() => []);
  if (page && !page.isClosed()) await screenshot(page, "failure.png").catch(() => {});
  process.exitCode = 1;
} finally {
  if (modelFixture) await modelFixture.close();
  if (page && !page.isClosed()) await Promise.race([
    page.close().catch(() => {}),
    new Promise((resolve) => setTimeout(resolve, 3000).unref()),
  ]);
  if (child?.pid && child.exitCode === null && child.signalCode === null) {
    // A connected CDP browser can wait indefinitely for a failed native app.
    // Close only this run's child tree before waiting for the CDP connection.
    if (process.platform === "win32") {
      const stop = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, stdio: "ignore" });
      await new Promise((resolve) => { stop.once("exit", resolve); stop.once("error", resolve); });
    } else child.kill();
  }
  if (browser) await Promise.race([
    browser.close().catch(() => {}),
    new Promise((resolve) => setTimeout(resolve, 3000).unref()),
  ]);
  report.handshakeTimeouts = (log.match(/Timeout de handshake:/gu) ?? []).length;
  report.sidecarRetries = (log.match(/Reintentando el sidecar/gu) ?? []).length;
  report.warnings = report.sidecarRetries > 0 ? ["Startup required sidecar recovery; this run does not prove stable startup"] : [];
  await writeFile(path.join(output, "electron.log"), log);
  await writeFile(path.join(output, "qa-report.json"), `${JSON.stringify(report, null, 2)}\n`);
  // El perfil es temporal: se retira si la corrida paso (salvo --keep-profile on); si falla se conserva para diagnostico.
  const keepProfile = options["--keep-profile"] === "on" || report.result !== "passed";
  const profileRemoved = keepProfile ? false : await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }).then(() => true, () => false);
  console.log(JSON.stringify({ result: report.result, checks: report.checks, output, profile, profileRemoved, error: report.error }));
}
