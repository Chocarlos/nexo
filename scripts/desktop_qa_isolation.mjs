// Sandbox settings acceptance through the packaged UI. No store writes or fake IPC.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";

export async function checkIsolation({ page: initialPage, expect, report, profile, audit, capture, restart }) {
  let page = initialPage;
  const conversationId = report.projectFixture.conversationId;
  const preferencePath = path.join(profile, "isolation.json");
  const persisted = async () => JSON.parse(await readFile(preferencePath, "utf8"));
  const evidence = report.isolation = { events: [], note: "Settings/confirmation/persistence acceptance, not a proof that untrusted code was executed in a real sandbox." };
  const section = () => page.getByRole("region", { name: "Aislamiento de ejecución", exact: true });
  const events = () => page.evaluate(() => window.__isolationQa.events);
  const latest = async () => (await events()).filter((event) => event.conversationId === conversationId && event.type === "isolation.changed").at(-1)?.isolation;
  const observe = () => page.evaluate(() => {
    window.__isolationQa = { events: [] };
    window.nexo.onEvent((event) => {
      if ((event.type === "isolation.changed" || event.type === "error") && typeof event.id === "string" && event.id.startsWith("desktop-isolation-")) {
        window.__isolationQa.events.push({ type: event.type, id: event.id, conversationId: event.conversation_id,
          ...(event.type === "isolation.changed" ? { isolation: event.isolation } : { message: event.message }) });
        if (window.__isolationQa.events.length > 100) window.__isolationQa.events.shift();
      }
    });
  });
  const open = async () => {
    await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
    await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
    await expect(page.locator("textarea.cmp-input")).toBeEditable({ timeout: 20_000 });
    const before = (await events()).length;
    await page.locator("nav.rail").getByRole("button", { name: "Ajustes", exact: true }).click();
    await page.locator(".settings-nav").getByRole("button", { name: "General", exact: true }).click();
    await expect(section().getByRole("radiogroup", { name: "Cuándo aislar", exact: true })).toBeVisible({ timeout: 30_000 });
    await expect.poll(async () => (await events()).slice(before).filter((event) => event.conversationId === conversationId && event.type === "isolation.changed").length,
      { timeout: 30_000 }).toBeGreaterThan(0);
  };
  const change = async (action, changes) => {
    const before = (await events()).length;
    await action();
    await expect.poll(async () => (await events()).slice(before).filter((event) => event.conversationId === conversationId && event.type === "isolation.changed")
      .at(-1)?.isolation.preferences, { timeout: 30_000 }).toMatchObject(changes);
    const view = await latest();
    assert.deepEqual(await persisted(), view.preferences, "On-disk preferences differ from the acknowledged UI change");
    return view;
  };
  const mode = (label, value) => change(() => section().getByRole("radio", { name: label, exact: true }).click(), { mode: value });
  const session = (label, value) => change(() => section().getByRole("radio", { name: label, exact: true }).click(), { session: value });
  const host = () => section().getByRole("switch", { name: "Ejecutar en mi equipo lo que apruebo", exact: true });
  // React Aria intentionally clips the input; its visible label is the native pointer target.
  const clickHost = () => section().locator("label.ui-switch").click();

  try {
    await observe();
    await open();
    const original = await latest();
    assert.deepEqual(original.env_locked, [], "Scenario must not inherit sandbox environment overrides");
    assert.equal(original.preferences.host_on_approval, false, "Fresh profile must not opt into host execution");
    evidence.initial = original;
    await mode("Estricto", "strict");
    await expect(section().getByRole("radio", { name: "Estricto", exact: true })).toBeChecked();
    await session("Sesión persistente", "persistent");
    report.checks.push("isolation: real UI reads the negotiated tier and acknowledges mode/session changes in the frozen sidecar and on disk");

    const beforeCancel = await readFile(preferencePath, "utf8");
    const beforeEvents = (await events()).length;
    await host().focus();
    await page.keyboard.press("Space");
    const dialog = page.getByRole("alertdialog", { name: "Ejecutar en tu equipo lo que apruebas", exact: true });
    await expect(dialog).toContainText("bajo tu responsabilidad");
    await dialog.getByRole("button", { name: "Cancelar", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(host()).not.toBeChecked();
    assert.equal(await readFile(preferencePath, "utf8"), beforeCancel, "Cancelling host opt-in changed persistent preferences");
    assert.equal((await events()).length, beforeEvents, "Cancelling host opt-in unexpectedly requested a runtime change");
    await change(async () => {
      await clickHost();
      await dialog.getByRole("button", { name: "Ejecutar en mi equipo", exact: true }).click();
    }, { host_on_approval: true });
    await expect(host()).toBeChecked();
    await change(clickHost, { host_on_approval: false });
    await expect(host()).not.toBeChecked();
    report.checks.push("isolation: cancelling host execution preserves bytes; explicit native confirmation enables it and switching off restores the default");

    await section().getByLabel("Memoria máxima", { exact: true }).fill("4g");
    await section().getByLabel("Procesos máximos", { exact: true }).fill("512");
    const changed = await change(() => section().getByRole("button", { name: "Aplicar", exact: true }).click(), { memory: "4g", pids_limit: 512 });
    assert.equal(changed.restart_required, true, "Resource changes must request a restart");
    await expect(section().getByRole("status")).toContainText("Reinicia Nexo");

    const beforeInvalid = await readFile(preferencePath, "utf8");
    const beforeError = (await events()).length;
    await section().getByLabel("Memoria máxima", { exact: true }).fill("invalid-memory");
    await section().getByRole("button", { name: "Aplicar", exact: true }).click();
    await expect(section().getByRole("alert")).toContainText("rechazó");
    const refusal = (await events()).slice(beforeError).find((event) => event.type === "error" && event.conversationId === conversationId);
    assert(refusal && refusal.message.startsWith("isolation.set: ValueError:"), "Expected the real backend's correlated validation refusal");
    assert.equal(await readFile(preferencePath, "utf8"), beforeInvalid, "Rejected settings changed persistent preferences");
    await section().getByRole("button", { name: "Volver a consultar", exact: true }).click();
    await expect(section().getByRole("alert")).toHaveCount(0);
    await expect(section().getByLabel("Memoria máxima", { exact: true })).toHaveValue("4g");
    report.checks.push("isolation: advanced limits persist with restart warning; invalid memory is rejected by the backend without overwriting the saved state");

    for (const [theme, label] of [["dark", "Oscuro"], ["light", "Claro"]]) {
      await page.locator(".settings-nav").getByRole("button", { name: "Apariencia", exact: true }).click();
      await page.getByRole("radio", { name: label, exact: true }).click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await page.locator(".settings-nav").getByRole("button", { name: "General", exact: true }).click();
      await expect(section().getByRole("radio", { name: "Estricto", exact: true })).toBeChecked({ timeout: 30_000 });
      await audit(`isolation-settings-${theme}`);
      await capture(`desktop-isolation-${theme}.png`);
    }

    evidence.beforeRestart = await latest();
    evidence.events.push(...await events());
    const restarted = await restart();
    page = restarted.page;
    evidence.restart = { previousPid: restarted.previousPid, pid: restarted.pid };
    await observe();
    await open();
    const restored = await latest();
    assert.deepEqual(restored.preferences, evidence.beforeRestart.preferences, "Native restart lost acknowledged preferences");
    assert.equal(restored.restart_required, false, "Fresh sidecar did not apply persisted resource settings");
    await expect(section().getByRole("radio", { name: "Estricto", exact: true })).toBeChecked();
    await expect(section().getByRole("radio", { name: "Sesión persistente", exact: true })).toBeChecked();
    await expect(host()).not.toBeChecked();
    evidence.afterRestart = restored;
    await audit("isolation-after-restart-light");
    await capture("desktop-isolation-after-restart.png");
    report.checks.push("isolation: clean native app/sidecar restart preserves mode, session, host default and advanced limits, clearing the restart warning");

    await mode("Solo repos no confiables", original.preferences.mode);
    await session("Uno por comando", original.preferences.session);
    await section().getByLabel("Memoria máxima", { exact: true }).fill(original.preferences.memory);
    await section().getByLabel("Procesos máximos", { exact: true }).fill(String(original.preferences.pids_limit));
    await change(() => section().getByRole("button", { name: "Aplicar", exact: true }).click(), original.preferences);
    assert.deepEqual(await persisted(), original.preferences, "Failed to restore original temporary-profile preferences");
    evidence.finalPreferences = await persisted();
    evidence.preferencePath = preferencePath;
  } finally {
    if (!page.isClosed()) evidence.events.push(...await events());
  }
  assert(evidence.events.every((event) => event.conversationId === conversationId), "Isolation evidence belongs to another conversation");
  report.checks.push("isolation: original preferences restored through UI in the temporary QA profile");
}
