// Acceptance actions in the real packaged window. No store writes or fake IPC.
import assert from "node:assert/strict";
import { readdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";

export async function observeQaEvents(page) {
  await page.evaluate(() => {
    window.__nativeQa = { events: [] };
    window.nexo.onEvent((event) => {
      // Retain contract evidence only, never prompts, logs or attachment text.
      // `t` (ms de la pagina) permite situar donde se pierde el tiempo de un turno lento; `log` conserva solo nivel y
      // el comienzo del mensaje del sidecar (no contiene prompts ni adjuntos).
      const entry = { type: event.type, conversationId: event.conversation_id, t: Math.round(performance.now()) };
      if (event.type === "log") Object.assign(entry, { level: event.level, message: String(event.message ?? "").slice(0, 160) });
      if (event.type === "tool.result") Object.assign(entry, { tool: event.name, status: event.result?.status });
      if (event.type === "turn.end" || event.type === "runtime.status") entry.status = event.status;
      if (event.type === "error" && typeof event.code === "string") entry.code = event.code;
      if (event.type === "mission.snapshot" && event.mission) {
        Object.assign(entry, { missionId: event.mission.mission_id, status: event.mission.status,
          phase: event.mission.phase, active: event.mission.active, jobId: event.mission.job_id,
          steps: event.mission.steps.length, treeNodes: event.mission.tree.length });
      }
      // Library maintenance answers carry only stable codes or exception class names.
      if (typeof event.id === "string" && event.id.startsWith("desktop-view-library-")) Object.assign(entry, { id: event.id, message: event.type === "error" ? event.message : undefined });
      window.__nativeQa.events.push(entry);
      // Los recorridos largos marcan posiciones con events.length y leen events.slice(inicio): el tope no debe alcanzarse.
      if (window.__nativeQa.events.length > 20_000) window.__nativeQa.events.shift();
    });
  });
}

/**
 * Espera a que el flujo de eventos del puente se aquiete. Cambiar de conversacion o de modo recarga alcance, historial y
 * catalogos de forma asincrona y descarta el borrador del compositor, mientras el compositor ya esta editable: escribir
 * antes de que termine pierde el texto (en maquinas lentas la recarga tarda mas que cualquier espera fija).
 */
async function waitForQuiet(page, { idleMs = 800, capMs = 20_000 } = {}) {
  const count = () => page.evaluate(() => window.__nativeQa?.events.length ?? 0);
  const deadline = Date.now() + capMs;
  let last = await count();
  let changedAt = Date.now();
  while (Date.now() < deadline) {
    await page.waitForTimeout(100);
    const now = await count();
    if (now !== last) {
      last = now;
      changedAt = Date.now();
    } else if (Date.now() - changedAt >= idleMs) return;
  }
}

async function activateProject(page, expect) {
  await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
  // The row's accessible name also includes relative time and mission status.
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  await expect(page.locator("textarea.cmp-input")).toBeEditable({ timeout: 15_000 });
  await waitForQuiet(page);
}

/**
 * Borrar conversaciones con el sidecar real: la abierta que trabaja (se detiene y se borra), la abierta quieta con la palabra
 * apagada en Ajustes, y una que no para a tiempo (no se borra nada y se puede reintentar). Solo acciones de la ventana real.
 */
export async function checkConversationDelete({ page, expect, report, profile, modelFixture, audit, capture }) {
  assert(modelFixture, "Conversation delete requires the loopback model fixture");
  // Un recorrido anterior (la persistencia del shell) recarga la pagina y con ella se pierde el observador de eventos.
  if (!(await page.evaluate(() => Boolean(window.__nativeQa)))) await observeQaEvents(page);
  // El sidecar guarda las conversaciones en la carpeta de datos del usuario de Electron (el perfil temporal).
  const conversationsRoot = path.join(profile, "conversations");
  const listDirs = async () => (await readdir(conversationsRoot, { withFileTypes: true }))
    .filter((entry) => entry.isDirectory() && !entry.name.startsWith(".")).map((entry) => entry.name).sort();
  const mark = () => page.evaluate(() => window.__nativeQa.events.length);
  const since = (start) => page.evaluate((start) => window.__nativeQa.events.slice(start), start);
  const rows = page.locator("nav.side-list .side-item");
  const activeRow = page.locator("nav.side-list .side-item.on");
  const composer = page.locator("textarea.cmp-input");
  const outcomes = {};
  // Solo cuentan las peticiones de chat: el listado de modelos de una conversacion nueva tambien llega al fixture.
  const chatRequests = () => modelFixture.stats.requests.filter((request) => request.path === "/api/chat").length;

  const newConversation = async () => {
    await page.locator("button.side-new").click();
    await expect(composer).toBeEditable({ timeout: 15_000 });
    await waitForQuiet(page);
  };
  const send = async (text) => {
    await page.getByRole("button", { name: /^Modo de trabajo:/u }).click();
    await page.getByRole("menuitemradio", { name: /^Automático/u }).click();
    await waitForQuiet(page);
    await composer.fill(text);
    await expect(composer).toHaveValue(text);
    await page.locator("button.send:not(.stop)").click();
  };
  const openDeleteDialog = async () => {
    await activeRow.hover();
    await activeRow.getByRole("button", { name: /^Acciones de/u }).click({ force: true });
    await page.getByRole("menuitem", { name: /^Borrar/u }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible({ timeout: 10_000 });
    return dialog;
  };
  const confirmDelete = async (dialog, { phrase = true } = {}) => {
    if (phrase) await dialog.getByRole("textbox").fill("borrar");
    else await expect(dialog.getByRole("textbox")).toHaveCount(0);
    await dialog.getByRole("button", { name: "Borrar definitivamente", exact: true }).click();
  };
  const toggleDeletePhrase = async () => {
    await page.locator("nav.rail").getByRole("button", { name: "Ajustes", exact: true }).click();
    await page.getByRole("button", { name: "General", exact: true }).click();
    await page.locator("label.ui-switch").first().click();
    await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
  };

  // --- A) la abierta que esta trabajando: se detiene su turno y se borra ---
  await newConversation();
  modelFixture.stats.responseDelayMs = 4000;
  const chatBeforeA = chatRequests();
  const startA = await mark();
  await send("QA borrar mientras trabaja");
  await expect.poll(chatRequests, { timeout: 30_000 }).toBeGreaterThan(chatBeforeA);
  await expect(activeRow.getByRole("img", { name: "Trabajando", exact: true })).toBeVisible({ timeout: 15_000 });
  const dirsBeforeA = await listDirs();
  const rowsBeforeA = await rows.count();
  const dialogA = await openDeleteDialog();
  await expect(dialogA.getByText("Es la abierta y tiene trabajo en curso", { exact: true })).toBeVisible();
  await audit("delete-dialog-open-and-working-light");
  await capture("desktop-delete-dialog.png");
  await confirmDelete(dialogA);
  await expect.poll(async () => (await since(startA)).some((e) => e.type === "conversation.deleted"), { timeout: 40_000 }).toBe(true);
  const eventsA = await since(startA);
  const deletedA = eventsA.find((e) => e.type === "conversation.deleted").conversationId;
  const dirsAfterA = await listDirs();
  assert(dirsBeforeA.includes(deletedA), "The conversation had no private directory before deletion");
  assert(!dirsAfterA.includes(deletedA), "The deleted conversation directory is still on disk");
  assert.deepEqual(dirsAfterA, dirsBeforeA.filter((id) => id !== deletedA), "Deleting one conversation changed other conversations");
  assert(eventsA.some((e) => e.type === "turn.end" && e.conversationId === deletedA && e.status === "cancelled"), "The running turn was not cancelled before deleting");
  assert(!eventsA.some((e) => e.type === "error"), `Unexpected error events: ${JSON.stringify(eventsA.filter((e) => e.type === "error"))}`);
  await expect(rows).toHaveCount(rowsBeforeA - 1);
  await expect(activeRow).toHaveCount(1);
  await expect(composer).toBeEditable({ timeout: 15_000 });
  outcomes.runningOpen = { deleted: deletedA, turnCancelled: true, landedOnAnother: true };
  report.checks.push("native delete of the open conversation while its turn runs: turn cancelled, session closed, private directory removed, app lands on another conversation, no error events");

  // --- B) la abierta quieta, con la palabra de confirmacion apagada en Ajustes ---
  await toggleDeletePhrase();
  await newConversation();
  const dirsBeforeB = await listDirs();
  const startB = await mark();
  const dialogB = await openDeleteDialog();
  await expect(dialogB.getByText("Es la conversación abierta", { exact: true })).toBeVisible();
  await expect(dialogB.getByRole("button", { name: "Cancelar", exact: true })).toBeFocused();
  await confirmDelete(dialogB, { phrase: false });
  await expect.poll(async () => (await since(startB)).some((e) => e.type === "conversation.deleted"), { timeout: 30_000 }).toBe(true);
  const deletedB = (await since(startB)).find((e) => e.type === "conversation.deleted").conversationId;
  assert(!(await listDirs()).includes(deletedB), "The idle open conversation directory is still on disk");
  await expect(activeRow).toHaveCount(1);
  await toggleDeletePhrase(); // vuelve a la palabra activada (preferencia de la ventana)
  outcomes.idleOpenWithoutPhrase = { deleted: deletedB, dirsBefore: dirsBeforeB.length };
  report.checks.push("native delete of an idle open conversation with the typed word switched off in Settings -> General: no text field, Cancel focused, directory removed");

  // --- C) no para a tiempo: no se borra nada, avisa y se puede reintentar ---
  await newConversation();
  modelFixture.stats.responseDelayMs = 90_000;
  const chatBeforeC = chatRequests();
  const startC = await mark();
  await send("QA borrar sin que pare");
  await expect.poll(chatRequests, { timeout: 30_000 }).toBeGreaterThan(chatBeforeC);
  await expect.poll(async () => (await since(startC)).some((e) => e.type === "turn.start"), { timeout: 30_000 }).toBe(true);
  await expect(activeRow.getByRole("img", { name: "Trabajando", exact: true })).toBeVisible({ timeout: 15_000 });
  const idC = (await since(startC)).find((e) => e.type === "turn.start").conversationId;
  const dirsBeforeC = await listDirs();
  assert(dirsBeforeC.includes(idC), "The held conversation has no private directory");
  const dialogC = await openDeleteDialog();
  await confirmDelete(dialogC);
  await expect(page.getByText(/La conversación sigue trabajando: se le pidió detenerse/u)).toBeVisible({ timeout: 40_000 });
  assert.deepEqual(await listDirs(), dirsBeforeC, "A delete that could not stop the work removed data");
  assert(!(await since(startC)).some((e) => e.type === "conversation.deleted"), "conversation.deleted was emitted although the work did not stop");
  await expect(activeRow).toHaveCount(1);
  modelFixture.abortOpenRequests(); // el modelo se cae: el turno termina y la conversacion queda libre
  await expect.poll(async () => (await since(startC)).some((e) => e.type === "turn.end" && e.conversationId === idC), { timeout: 40_000 }).toBe(true);
  const retry = await openDeleteDialog();
  await confirmDelete(retry);
  await expect.poll(async () => (await since(startC)).some((e) => e.type === "conversation.deleted" && e.conversationId === idC), { timeout: 40_000 }).toBe(true);
  assert(!(await listDirs()).includes(idC), "The retried delete left the directory on disk");
  outcomes.slowToStop = { deleted: idC, firstAttemptRefusedWithoutDeleting: true, retryDeleted: true };
  report.checks.push("native delete that cannot stop the work in time: accented notice, nothing deleted (directory and row intact), retry succeeds once the turn ends");

  modelFixture.stats.responseDelayMs = undefined;
  report.conversationDelete = outcomes;
}

export async function checkRuntimeViews({ page, expect, report, audit, capture }) {
  await activateProject(page, expect);
  const rail = page.locator("nav.rail");
  for (const [nav, eventType, visible] of [
    ["Revisión y worktrees", "review.snapshot", "Estado git"],
    ["Memoria y conocimiento", "memory.snapshot", "Memoria operativa"],
    ["Observabilidad", "observability.snapshot", "Historial del proyecto"],
    ["Biblioteca: skills, plugins, extras y MCP", "library.snapshot", "Skills"],
  ]) {
    const before = await page.evaluate((type) => window.__nativeQa.events.filter((e) => e.type === type).length, eventType);
    await rail.getByRole("button", { name: nav, exact: true }).click();
    await expect.poll(() => page.evaluate((type) => window.__nativeQa.events.filter((e) => e.type === type).length, eventType), { timeout: 20_000 }).toBeGreaterThan(before);
    await expect(page.getByRole("heading", { name: visible, exact: true }).first()).toBeVisible();
    await expect(page.locator("[aria-busy='true']")).toHaveCount(0);
    assert.deepEqual(await page.getByRole("alert").allTextContents(), [], `${nav} shows an error`);
    await audit(`${eventType}-light`);
    await capture(`desktop-${eventType.split(".")[0]}.png`);
  }
  const toggle = page.getByRole("checkbox", { name: /^Desactivar /u }).first();
  await expect(toggle).toBeEnabled();
  const disableLabel = await toggle.getAttribute("aria-label");
  const skillName = disableLabel.slice("Desactivar ".length);
  await toggle.click();
  const enable = page.getByRole("checkbox", { name: `Activar ${skillName}`, exact: true });
  await expect(enable).not.toBeChecked();
  await expect(enable).toBeEnabled();
  await page.getByRole("button", { name: "Actualizar", exact: true }).click();
  await expect(enable).not.toBeChecked();
  await expect(enable).toBeEnabled();
  await enable.click();
  await expect(page.getByRole("checkbox", { name: disableLabel, exact: true })).toBeChecked();
  report.checks.push("review, memory, observability and library receive real runtime snapshots; native skill toggle survives refresh and is restored");

  await rail.getByRole("button", { name: "Biblioteca: skills, plugins, extras y MCP", exact: true }).click();
  const manage = page.getByRole("region", { name: "Gestionar paquetes locales", exact: true });
  await expect(manage).toBeVisible({ timeout: 20_000 });
  await expect(manage.getByRole("button", { name: "Instalar Skill desde ZIP…", exact: true })).toBeEnabled();
  await manage.getByRole("button", { name: "Retirar QA Skill", exact: true }).click();
  const review = manage.getByRole("region", { name: "Revisar y confirmar", exact: true });
  await expect(review.or(manage.getByRole("alert"))).toBeVisible({ timeout: 20_000 });
  const refused = await manage.getByRole("alert").allTextContents();
  report.libraryEvents = await page.evaluate(() => window.__nativeQa.events.filter((e) => e.id));
  assert.deepEqual(refused, [], `Package removal refused: ${refused.join(" | ")} ${JSON.stringify(report.libraryEvents)}`);
  await expect(review).toContainText("SHA-256");
  await expect(review.getByRole("button", { name: "Confirmar operación", exact: true })).toBeDisabled();
  await review.getByLabel("Escribe la confirmación", { exact: true }).fill("remove_skill qa-skill");
  await audit("library-package-review-light");
  await review.getByRole("button", { name: "Confirmar operación", exact: true }).click();
  await expect(manage.getByText("Paquete retirado", { exact: true })).toBeVisible({ timeout: 20_000 });
  await expect(manage.getByRole("button", { name: "Retirar QA Skill", exact: true })).toHaveCount(0, { timeout: 20_000 });
  assert.deepEqual(await page.getByRole("alert").allTextContents(), [], "Package removal shows an error");
  await capture("desktop-library-removed.png");
  report.libraryActions = { removal: "workspace Skill removed through preview, written token and one-use grant via real IPC/sidecar", install: "native OS ZIP picker not exercised over CDP; covered by bridge/IPC tests" };
  report.checks.push("native library package management previews a workspace Skill, requires the exact written token and removes it through the real sidecar");

  await rail.getByRole("button", { name: "Diagnóstico", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Estado del producto", exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__nativeQa.events.some((e) => e.type === "diagnostics.snapshot")), { timeout: 20_000 }).toBe(true);
  await page.getByRole("button", { name: "Ejecutar doctor", exact: true }).click();
  const result = page.getByRole("region", { name: "Resultado del doctor", exact: true });
  await expect(result).toBeVisible({ timeout: 30_000 });
  await expect(result.locator("li")).not.toHaveCount(0);
  report.doctor = { note: "Real doctor report, including environment warnings; not an assertion that every optional component is installed.", checks: await result.locator("li").count() };
  await audit("diagnostics-doctor-light");
  await capture("desktop-doctor.png");
  report.checks.push("native diagnostics executes doctor via real frozen sidecar and renders its result checks");

  // Licencia y actualizaciones: tarjetas plegables dentro de la columna de Diagnostico (nacen plegadas).
  // Canal de actualizaciones: solo la ruta sin red. Una busqueda real contactaria a GitHub y no se ejercita aqui.
  const maintenance = page.locator("section[aria-labelledby='dg-maintenance']");
  await expect(maintenance.getByRole("heading", { name: "Licencia y actualizaciones", exact: true })).toBeVisible();
  for (const name of ["Licencia", "Actualizaciones locales del runtime", "Canal de actualizaciones"]) {
    await expect(maintenance.getByRole("button", { name, exact: true })).toHaveAttribute("aria-expanded", "false");
  }
  await maintenance.getByRole("button", { name: "Canal de actualizaciones", exact: true }).click();
  await expect(maintenance.getByRole("button", { name: "Canal de actualizaciones", exact: true })).toHaveAttribute("aria-expanded", "true");
  const channel = maintenance.getByRole("group", { name: "Canal de actualizaciones", exact: true });
  await expect(channel).toBeVisible();
  const search = channel.getByRole("button", { name: "Buscar actualización", exact: true });
  await expect(channel.getByLabel("Repositorio de GitHub", { exact: true })).toHaveValue("");
  await expect(search).toBeDisabled();
  await channel.getByLabel("Repositorio de GitHub", { exact: true }).fill("https://github.com/owner/nexo");
  await expect(channel).toContainText("Escribe el repositorio con el formato propietario/nombre.");
  await expect(search).toBeDisabled();
  await audit("diagnostics-release-channel-light");
  await capture("desktop-release-channel.png");
  assert.equal(await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "release.channel.result").length), 0, "Release channel answered without a user action");
  report.releaseChannel = { note: "Section negotiated through the real frozen sidecar; invalid input blocks the search and no release.channel event occurs. Real GitHub discovery/download not exercised natively." };
  report.checks.push("native diagnostics folds license, local runtime updates and the update channel into collapsible cards inside the page column, shows the channel with no default repository, rejects a malformed owner/repo before any request and emits no release.channel event");
}

export async function checkAttachments({ page, expect, report, profile, modelFixture, audit, capture }) {
  await activateProject(page, expect);
  const fixture = path.join(profile, "qa-note.txt");
  const original = "QA_ORIGINAL_NOTE el valor inicial es azul.\n";
  const corrected = "QA_CORRECTED_NOTE el valor revisado es verde.";
  await writeFile(fixture, original);
  const turnsBefore = await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.start").length);
  const box = await page.locator("textarea.cmp-input").boundingBox();
  assert(box, "Composer has no native drop target");
  const cdp = await page.context().newCDPSession(page);
  try {
    const drag = { x: box.x + box.width / 2, y: box.y + box.height / 2,
      data: { items: [], files: [fixture], dragOperationsMask: 1 } };
    for (const type of ["dragEnter", "dragOver", "drop"]) await cdp.send("Input.dispatchDragEvent", { type, ...drag });
  } finally { await cdp.detach(); }
  const attachment = page.getByRole("list", { name: "Archivos adjuntos", exact: true });
  await expect(attachment).toContainText("qa-note.txt", { timeout: 20_000 });
  assert.equal(await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.start").length), turnsBefore, "Dropping a file unexpectedly sent a turn");
  await attachment.getByRole("button", { name: "Extraer texto de qa-note.txt", exact: true }).click();
  const extraction = page.getByRole("region", { name: "Texto extraído del adjunto", exact: true });
  await expect(extraction).toContainText("QA_ORIGINAL_NOTE", { timeout: 20_000 });
  await extraction.getByRole("button", { name: "Editar texto", exact: true }).click();
  const editor = extraction.getByRole("textbox", { name: "Texto corregido del adjunto", exact: true });
  await editor.fill("QA_DISCARDED_NOTE borrador cancelado.");
  await extraction.getByRole("button", { name: "Cancelar", exact: true }).click();
  await expect(extraction).toContainText("QA_ORIGINAL_NOTE");
  await expect(extraction).not.toContainText("QA_DISCARDED_NOTE");
  await extraction.getByRole("button", { name: "Editar texto", exact: true }).click();
  await editor.fill(corrected);
  await extraction.getByRole("button", { name: "Guardar corrección", exact: true }).click();
  await expect(extraction).toContainText("Corrección guardada", { timeout: 15_000 });
  await expect(extraction).toContainText(corrected);
  assert.equal(await readFile(fixture, "utf8"), original, "Extraction correction modified the source file");
  await attachment.getByRole("button", { name: "Extraer texto de qa-note.txt", exact: true }).click();
  await expect(extraction).toContainText(corrected);
  await audit("attachment-correction-light");
  await capture("desktop-attachment-corrected.png");
  assert(modelFixture, "Attachment send requires the explicit loopback fixture");
  await page.locator("textarea.cmp-input").fill("Hola, resume la nota adjunta brevemente.");
  await page.locator("button.send:not(.stop)").click();
  await expect.poll(() => modelFixture.stats.requests.some((e) => e.correctedAttachmentSeen), { timeout: 30_000 }).toBe(true);
  await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("log")).toContainText("qa-note.txt");
  report.attachments = { input: "Chromium native file drag through real preload/main staging; OS picker not exercised", sourceUnchanged: true, correctionReachedModelAdapter: true };
  report.checks.push("native file drop stages without autosend; extraction cancel preserves canonical text; correction persists across extraction and reaches model adapter without changing source bytes");
}

export async function checkMission({ page, expect, report, modelFixture, audit, capture }) {
  await activateProject(page, expect);
  await page.getByRole("button", { name: /^Modo de trabajo:/u }).click();
  await page.getByRole("menuitemradio", { name: /^Autónomo/u }).click();
  await waitForQuiet(page);
  const missionPrompt = "Revisa greeting.py y explica su funcion sin modificar archivos.";
  const composer = page.locator("textarea.cmp-input");
  await composer.fill(missionPrompt);
  await expect(composer).toHaveValue(missionPrompt);
  const start = await page.evaluate(() => window.__nativeQa.events.length);
  await page.locator("button.send:not(.stop)").click();
  // Un envio que no arranca turno (borrador perdido, modo reiniciado) no es una mision sin snapshots: se distingue aqui
  // y se vuelca el estado del compositor para diagnosticarlo.
  const turnStarted = await expect.poll(() => page.evaluate((start) => window.__nativeQa.events.slice(start).some((e) => e.type === "turn.start"), start), { timeout: 15_000 }).toBe(true).then(() => true, () => false);
  if (!turnStarted) {
    const state = await page.evaluate((start) => ({
      composer: document.querySelector("textarea.cmp-input")?.value ?? null,
      sendDisabled: document.querySelector("button.send:not(.stop)")?.hasAttribute("disabled") ?? null,
      mode: [...document.querySelectorAll("button")].find((b) => /^Modo de trabajo:/u.test(b.getAttribute("aria-label") ?? b.textContent ?? ""))?.textContent ?? null,
      events: window.__nativeQa.events.slice(start).map((e) => e.type),
    }), start);
    assert.fail(`Sending the mission prompt did not start a turn: ${JSON.stringify(state)}`);
  }
  const summary = page.getByRole("region", { name: "Resumen de la misión", exact: true });
  await expect(summary).toBeVisible({ timeout: 30_000 });
  await expect.poll(() => page.evaluate((start) => window.__nativeQa.events.slice(start).some((e) => e.type === "mission.snapshot" && !e.active), start), { timeout: 90_000 }).toBe(true);
  await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 15_000 });
  report.missionEvents = await page.evaluate((start) => window.__nativeQa.events.slice(start).filter((e) => ["mission.snapshot", "turn.end"].includes(e.type)), start);
  const snapshots = report.missionEvents.filter((e) => e.type === "mission.snapshot");
  assert(snapshots.some((e) => e.active), "No live mission snapshot");
  const final = snapshots.at(-1);
  assert(final.jobId && final.steps > 0 && final.treeNodes > 0, "Mission ended without execution evidence");
  assert.equal(final.active, false);
  assert(report.missionEvents.findIndex((e) => e.type === "mission.snapshot") < report.missionEvents.findIndex((e) => e.type === "turn.end"), "Mission only appeared after turn.end");
  // A controlled model does not prove successful autonomous reasoning. Preserve the real result.
  report.missionOutcome = final.status;
  await audit("mission-terminal-light");
  await capture("desktop-mission.png");
  report.checks.push("native Autonomous selection creates a real mission with live snapshots, job/steps/tree and terminal projection before turn.end; actual outcome recorded separately");

  modelFixture.stats.responseDelayMs = 3000;
  const cancelStart = await page.evaluate(() => window.__nativeQa.events.length);
  await page.locator("textarea.cmp-input").fill("Revisa consumer.py y explica su funcion sin modificar archivos.");
  await page.locator("button.send:not(.stop)").click();
  await summary.getByRole("button", { name: "Detener", exact: true }).click({ timeout: 20_000 });
  await expect.poll(() => page.evaluate((start) => window.__nativeQa.events.slice(start).some((e) => e.type === "mission.snapshot" && !e.active), start), { timeout: 30_000 }).toBe(true);
  await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 15_000 });
  report.cancelledMissionEvents = await page.evaluate((start) => window.__nativeQa.events.slice(start).filter((e) => ["mission.snapshot", "turn.end"].includes(e.type)), cancelStart);
  const cancelledFinal = report.cancelledMissionEvents.filter((e) => e.type === "mission.snapshot").at(-1);
  assert.equal(cancelledFinal.status, "cancelled", "Stop must not report completion or leave a running mission");
  await expect(summary).toContainText("Cancelada");
  await expect(summary.getByRole("button", { name: "Detener", exact: true })).toHaveCount(0);
  await audit("mission-cancelled-light");
  await capture("desktop-mission-cancelled.png");
  modelFixture.stats.responseDelayMs = 0;
  report.checks.push("native mission Stop reaches cancelled terminal snapshot, restores idle composer and removes live Stop control");

  const lastSnapshot = report.cancelledMissionEvents.filter((e) => e.type === "mission.snapshot").at(-1);
  await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
  const catalog = page.getByRole("region", { name: "Misiones", exact: true });
  await expect(catalog).toContainText("Revisa consumer.py y explica su funcion sin modificar archivos.", { timeout: 20_000 });
  await expect(catalog).toContainText("Revisa greeting.py y explica su funcion sin modificar archivos.");
  await expect(catalog).toContainText("Cancelada");
  await audit("home-missions-light");
  await capture("desktop-home-missions.png");
  // Same preload API the download button uses; the Blob save itself opens a native dialog, outside CDP.
  report.missionReport = await page.evaluate(({ conversationId, missionId }) => new Promise((resolve, reject) => {
    const id = `desktop-view-qa-report-${Date.now()}`;
    const timer = setTimeout(() => { off(); reject(new Error("mission.report timeout")); }, 20_000);
    const off = window.nexo.onEvent((event) => {
      if (event.id !== id) return;
      clearTimeout(timer); off();
      if (event.type === "mission.report") resolve({ filename: event.report.filename, truncated: event.report.truncated, mentionsGoal: event.report.content.includes("consumer.py") });
      else reject(new Error(event.type));
    });
    window.nexo.requestView(conversationId, "mission.report.get", id, { mission_id: missionId });
  }), { conversationId: lastSnapshot.conversationId, missionId: lastSnapshot.missionId });
  assert.equal(report.missionReport.filename, `nexo-mission-${lastSnapshot.missionId}.md`);
  assert(report.missionReport.mentionsGoal, "Mission report lacks the mission goal");
  report.checks.push("home lists persisted missions from the real catalog with terminal status; the redacted report is served for the owning conversation");
  await checkObservabilityGeometry({ page, expect, report, audit, capture });
}

// Con las misiones ya ejecutadas el registro de actividad y la lista de ejecuciones tienen varias filas reales: se miden por
// geometria (la deteccion automatica de layout no vio el solape original del registro) y se deja la captura del historial.
async function checkObservabilityGeometry({ page, expect, report, audit, capture }) {
  // Inicio now owns a new draft. Geometry must use the project whose missions populated these logs.
  await activateProject(page, expect);
  const snapshots = () => page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "observability.snapshot").length);
  const before = await snapshots();
  await page.locator("nav.rail").getByRole("button", { name: "Observabilidad", exact: true }).click();
  await expect.poll(snapshots, { timeout: 20_000 }).toBeGreaterThan(before);
  await expect(page.getByRole("heading", { name: "Historial del proyecto", exact: true }).first()).toBeVisible();
  await expect(page.locator("[aria-busy='true']")).toHaveCount(0);
  await page.locator("#obs-alog-h").scrollIntoViewIfNeeded();
  const measure = (headingId, rowSelector) => page.evaluate(({ headingId, rowSelector }) => {
    const box = (element) => { const rect = element.getBoundingClientRect(); return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, height: rect.height }; };
    const heading = document.getElementById(headingId);
    const card = heading?.closest(".obs-card");
    return {
      heading: heading ? box(heading) : null,
      card: card ? box(card) : null,
      rows: card ? [...card.querySelectorAll(rowSelector)].slice(0, 60).map(box) : [],
    };
  }, { headingId, rowSelector });
  const summary = {};
  for (const [name, headingId, rowSelector, minRows] of [["activityLog", "obs-alog-h", ".obs-hist-row", 3], ["runs", "obs-runs-h", ".obs-list-row", 1]]) {
    const { heading, card, rows } = await measure(headingId, rowSelector);
    assert(heading && card, `Observability ${name} card is missing`);
    assert(rows.length >= minRows, `Observability ${name} has ${rows.length} rows (expected at least ${minRows}): nothing populated to measure`);
    assert(rows[0].top >= heading.bottom - 0.5, `Observability ${name}: the first row overlaps its heading`);
    rows.forEach((row, index) => {
      assert(row.height > 0, `Observability ${name} row ${index} has no height`);
      if (index > 0) assert(row.top >= rows[index - 1].bottom - 0.5, `Observability ${name} row ${index} overlaps the previous one`);
    });
    summary[name] = { rows: rows.length, overlapping: 0 };
  }
  // Las tarjetas van en una rejilla de dos columnas: solo cuentan como solapadas si se intersecan en ambos ejes.
  const cards = await page.evaluate(() => [...document.querySelectorAll(".obs-card")].map((element) => {
    const rect = element.getBoundingClientRect();
    return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
  }));
  const intersect = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
  for (let first = 0; first < cards.length; first += 1) {
    for (let second = first + 1; second < cards.length; second += 1) assert(!intersect(cards[first], cards[second]), `Observability cards ${first} and ${second} overlap`);
  }
  summary.cards = cards.length;
  report.observabilityHistory = summary;
  await audit("observability-populated-light");
  // La auditoria mueve el scroll: el historial se vuelve a llevar a la vista y se exige que las primeras filas reales de
  // ejecuciones y de registro queden dentro del encuadre, para que la captura sea evidencia y no solo el comienzo de la pagina.
  await page.locator("#obs-runs-h").evaluate((element) => element.closest(".obs-card")?.scrollIntoView({ block: "start" }));
  const framed = await page.evaluate(() => {
    const within = (headingId, selector, count) => {
      const card = document.getElementById(headingId)?.closest(".obs-card");
      const rows = card ? [...card.querySelectorAll(selector)].slice(0, count) : [];
      return rows.length === count && rows.every((row) => { const rect = row.getBoundingClientRect(); return rect.top >= 0 && rect.bottom <= window.innerHeight; });
    };
    return { runs: within("obs-runs-h", ".obs-list-row", 1), activityLog: within("obs-alog-h", ".obs-hist-row", 3), viewport: [window.innerWidth, window.innerHeight] };
  });
  assert(framed.runs && framed.activityLog, `Observability evidence is not framed (first run and first log rows must be visible): ${JSON.stringify({ runs: framed.runs, activityLog: framed.activityLog, viewport: framed.viewport })}`);
  summary.framed = { runs: framed.runs, activityLog: framed.activityLog, viewport: framed.viewport };
  await capture("desktop-observability-history.png");
  report.checks.push(`observability with real history: ${summary.activityLog.rows} activity-log rows, ${summary.runs.rows} runs and ${summary.cards} cards measured without overlap (geometry), first run and first log rows inside the captured frame`);
}
