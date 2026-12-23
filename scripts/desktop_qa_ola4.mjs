// Ola 4: acciones visibles en el ASAR empaquetado y servicios reales del sidecar.
import assert from "node:assert/strict";
import { access, readFile } from "node:fs/promises";
import path from "node:path";

export async function checkOla4({ page, expect, report, modelFixture, capture, profile }) {
  const fixture = report.projectFixture.ola4;
  const rail = page.locator("nav.rail");
  const nav = (name) => rail.getByRole("button", { name, exact: true }).click();
  // The baseline /status probe creates a scratch conversation. These seeded
  // project actions must select their real owner through the native sidebar.
  await nav("Inicio");
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  await expect(page.locator("textarea.cmp-input")).toBeEditable({ timeout: 20_000 });
  const confirm = async (title, token, name = "Confirmar") => {
    const dialog = page.getByRole("alertdialog", { name: title, exact: true });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name, exact: true })).toBeDisabled();
    await dialog.getByRole("textbox").fill(token);
    await dialog.getByRole("button", { name, exact: true }).click();
    await expect(dialog).toHaveCount(0, { timeout: 120_000 });
  };
  await nav("Bandeja de aprobaciones");
  const inbox = page.locator("section[aria-labelledby='runtime-approvals-title']");
  await expect(inbox).toContainText("Riesgo");
  await inbox.getByRole("button", { name: "Revisar solicitud", exact: true }).first().click();
  const candidate = page.getByRole("region", { name: "Confirmar decisión MCP", exact: true });
  await expect(candidate).toContainText("SHA-256");
  await expect(candidate).not.toContainText("[REDACTED_TOKEN]");
  await expect(candidate).not.toContainText("QA private payload");
  await candidate.getByRole("button", { name: "Aprobar", exact: true }).click();
  await confirm("Confirmar decisión MCP", "mcp write_file", "Aprobar");
  await expect(inbox).toContainText("Solicitud MCP aprobada para un uso");
  await inbox.locator("li").filter({ hasText: "delete_file" }).getByRole("button", { name: "Revisar solicitud", exact: true }).click();
  await candidate.getByRole("button", { name: "Rechazar", exact: true }).click();
  await confirm("Confirmar decisión MCP", "mcp delete_file", "Rechazar");
  await expect(inbox).toContainText("Solicitud MCP rechazada");
  report.checks.push("approval center: persisted MCP request, server risk, exact payload digest, TTL and typed one-use grant through native UI");

  await page.locator(".tb-engine").click();
  const models = page.locator("section[aria-labelledby='mdl-manage']");
  await expect(models.getByRole("button", { name: "Probar conexión", exact: true })).toBeEnabled();
  await models.getByRole("button", { name: "Probar conexión", exact: true }).click();
  await expect(models.getByRole("status")).toContainText("ms", { timeout: 30_000 });
  await models.getByRole("button", { name: "Descargar modelo local", exact: true }).click();
  await confirm("Confirmar operación de modelos", "models");
  await expect(models.getByRole("status")).toContainText("Modelo descargado");
  assert(modelFixture.stats.requests.some((request) => request.path === "/api/pull"));
  await models.getByRole("button", { name: "Ejecutar benchmark local", exact: true }).click();
  await expect(models.getByRole("table")).toBeVisible({ timeout: 120_000 });
  await models.getByLabel("Orden de respaldo", { exact: true }).fill("local_fast,local_default");
  await models.getByRole("button", { name: "Guardar respaldo", exact: true }).click();
  await confirm("Confirmar operación de modelos", "models");
  await expect(models.getByRole("status")).toContainText("Orden de respaldo guardado");
  report.checks.push("models: connection, approved download, local benchmark and approved fallback order use real adapters against the deterministic loopback fixture (no actual model weights/inference)");

  await nav("Memoria y conocimiento");
  const memory = page.locator("section[aria-labelledby='memory-actions-title']");
  await expect(memory.getByRole("combobox").locator("option")).toHaveCount(2);
  await expect(memory.getByRole("button", { name: "Lanzar Dream", exact: true })).toBeEnabled();
  await memory.getByRole("button", { name: "Lanzar Dream", exact: true }).click();
  await confirm("Confirmar acción de memoria", "dream");
  await expect(memory.getByRole("status")).toBeVisible();
  const pattern = memory.getByRole("combobox");
  const value = await pattern.locator("option").nth(1).getAttribute("value");
  assert(value, "Missing seeded learned pattern");
  await pattern.selectOption(value);
  await memory.getByRole("button", { name: "Olvidar patrón", exact: true }).click();
  await confirm("Confirmar acción de memoria", "forget");
  await expect(pattern.locator(`option[value='${value}']`)).toHaveCount(0);
  report.checks.push("memory: explicit typed Dream consolidation and forgetting the selected pattern through real engine services");

  await nav("Biblioteca: skills, plugins, extras y MCP");
  const packages = page.getByRole("region", { name: "Gestionar paquetes locales", exact: true });
  const pluginAction = async (button, token) => {
    await packages.getByRole("button", { name: button, exact: true }).click();
    const review = packages.getByRole("region", { name: "Revisar y confirmar", exact: true });
    await expect(review).toContainText("permisos de tu usuario");
    await review.getByLabel("Escribe la confirmación", { exact: true }).fill(token);
    await review.getByRole("button", { name: "Confirmar operación", exact: true }).click();
    await expect(review).toHaveCount(0, { timeout: 20_000 });
  };
  await pluginAction("Activar qa-plugin", "enable_plugin qa-plugin");
  await expect(packages.getByRole("button", { name: "Desactivar qa-plugin", exact: true })).toBeEnabled();
  await pluginAction("Desactivar qa-plugin", "disable_plugin qa-plugin");
  await expect(packages.getByRole("button", { name: "Activar qa-plugin", exact: true })).toBeEnabled();
  if (process.env.NEXO_QA_NATIVE_PICKER === "1") {
    await pluginAction("Retirar qa-plugin", "remove_plugin qa-plugin");
    console.log(`NATIVE_PLUGIN_PICKER ${path.join(profile, "qa-plugin.zip")}`);
    await packages.getByRole("button", { name: "Instalar plugin desde ZIP…", exact: true }).click();
    const pluginPreview = packages.getByRole("region", { name: "Revisar y confirmar", exact: true });
    await expect(pluginPreview).toBeVisible({ timeout: 180_000 });
    await expect(pluginPreview).toContainText("permisos de tu usuario");
    await pluginPreview.getByLabel("Escribe la confirmación", { exact: true }).fill("install_plugin qa-plugin");
    await pluginPreview.getByRole("button", { name: "Confirmar operación", exact: true }).click();
    await expect(packages.getByRole("button", { name: "Activar qa-plugin", exact: true })).toBeEnabled();
    report.checks.push("plugins: native OS file picker selects the local ZIP; typed installation through actual preload/IPC/sidecar leaves it disabled");
  } else {
    (report.limitations ??= []).push("Plugin ZIP picker needs NEXO_QA_NATIVE_PICKER=1 and an interactive Windows session. Fixture installation uses the real installer; this run verifies native enable/disable and focused tests cover picker/IPC/installation.");
  }
  report.checks.push("plugins: static local fixture installed disabled by real installer; native enable/disable requires exact typed grant, shows user permissions and restart requirement");

  await nav("Inicio");
  const mission = page.locator(".home-mission").filter({ hasText: "QA reanudar y cancelar" });
  modelFixture.stats.responseDelayMs = 5000;
  await mission.getByRole("button", { name: "Reanudar misión", exact: true }).click();
  await expect(mission.getByRole("button", { name: "Cancelar misión", exact: true })).toBeEnabled();
  await mission.getByRole("button", { name: "Cancelar misión", exact: true }).click();
  await expect.poll(async () => {
    await page.getByRole("button", { name: "Actualizar", exact: true }).click();
    return mission.innerText();
  }, { timeout: 45_000 }).toContain("Cancelada");
  modelFixture.stats.responseDelayMs = 0;
  report.checks.push("missions: native catalog resumes a persisted blocked mission and cancels that continuation through real selected-job conductor");

  // Returning to Inicio creates a new draft; cleanup belongs to the seeded project.
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  await expect(page.locator("textarea.cmp-input")).toBeEditable({ timeout: 20_000 });
  await nav("Revisión y worktrees");
  const removeName = `Borrar el worktree ${fixture.worktree.replaceAll("\\", "/")}`;
  await page.getByRole("button", { name: removeName, exact: true }).click();
  await confirm("¿Borrar este worktree?", "remove qa-delete", "Borrar worktree");
  await expect(page.getByRole("button", { name: removeName, exact: true })).toHaveCount(0);
  await assert.rejects(access(fixture.worktree));
  report.checks.push("review: native typed cleanup removes the real managed Git worktree and refreshes the view");

  await nav("Diagnóstico");
  // Licencia y actualizaciones locales son tarjetas plegables (nacen plegadas): se abren como lo haria una persona.
  const maintenance = page.locator("section[aria-labelledby='dg-maintenance']");
  const unfold = async (name) => {
    const trigger = maintenance.getByRole("button", { name, exact: true });
    if ((await trigger.getAttribute("aria-expanded")) !== "true") await trigger.click();
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
  };
  await unfold("Licencia");
  await maintenance.getByLabel("Documento de licencia (JSON firmado)", { exact: true }).fill(JSON.stringify(fixture.licenseDocument));
  await maintenance.getByRole("button", { name: "Importar licencia", exact: true }).click();
  await confirm("Confirmar mantenimiento", "IMPORT-LICENSE", "Confirmar acción");
  await expect(maintenance).toContainText("Licencia importada y verificada.");
  await maintenance.getByRole("button", { name: "Retirar licencia", exact: true }).click();
  await confirm("Confirmar mantenimiento", "CONFIRM-CLEAR-LICENSE", "Confirmar acción");
  await expect(maintenance).toContainText("Licencia retirada; edición gratuita activa.");
  await unfold("Actualizaciones locales del runtime");
  await maintenance.getByRole("button", { name: "Aplicar al runtime", exact: true }).click();
  await confirm("Confirmar mantenimiento", "APPLY-RUNTIME-UPDATE", "Confirmar acción");
  // Si el paquete no llega al disco se deja constancia de lo que mostraba la tarjeta (estado, avisos, alertas).
  const installed = (value) => expect.poll(() => readFile(path.join(fixture.installation, "app.txt"), "utf8"), { timeout: 15_000 }).toBe(value);
  await installed("new").catch(async (failure) => {
    const card = await maintenance.innerText().catch(() => "");
    const alerts = await page.getByRole("alert").allTextContents().catch(() => []);
    throw new Error(`${failure.message}\nMaintenance card: ${card.replace(/\s+/gu, " ").slice(0, 900)}\nAlerts: ${JSON.stringify(alerts)}`);
  });
  await maintenance.getByRole("button", { name: "Deshacer actualización", exact: true }).click();
  await confirm("Confirmar mantenimiento", "ROLLBACK-RUNTIME-UPDATE", "Confirmar acción");
  await installed("old");
  report.checks.push("maintenance: signed QA license import/removal; signed offline update and durable rollback of isolated inactive runtime verified on disk");
  await capture("desktop-ola4-maintenance.png");

  await page.keyboard.press("Control+k");
  await page.keyboard.type("Ajustes");
  await expect(page.getByRole("dialog", { name: "Paleta de comandos", exact: true })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Buscar acciones y conversaciones", exact: true })).toHaveValue("Ajustes");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Ajustes", exact: true })).toBeVisible();
  await page.keyboard.press("Control+k");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog", { name: "Paleta de comandos", exact: true })).toHaveCount(0);
  await nav("Inicio");
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  const panels = page.getByRole("group", { name: "Panel lateral", exact: true });
  for (const name of ["Cambios", "Terminal", "Archivos", "Plan", "Capas"]) {
    const button = panels.getByRole("button", { name, exact: true });
    if (await button.getAttribute("aria-pressed") === "true") await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
  }
  const resize = page.getByRole("separator", { name: "Ancho del panel lateral", exact: true });
  await resize.focus();
  const before = Number(await resize.getAttribute("aria-valuenow"));
  await resize.press("ArrowLeft");
  await expect(resize).toHaveAttribute("aria-valuenow", String(before + 16));
  const box = await resize.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x - 32, box.y + box.height / 2, { steps: 5 });
  await page.mouse.up();
  const width = await resize.getAttribute("aria-valuenow");
  assert(Number(width) > before + 16);
  await page.reload();
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  if (!(await page.getByRole("separator", { name: "Ancho del panel lateral", exact: true }).count())) {
    await page.getByRole("group", { name: "Panel lateral", exact: true }).getByRole("button", { name: "Capas", exact: true }).click();
  }
  await expect(page.getByRole("separator", { name: "Ancho del panel lateral", exact: true })).toHaveAttribute("aria-valuenow", width);
  report.checks.push("shell: native Ctrl+K/Escape; five panels; panel splitter keyboard +16 and pointer drag persist after reload");
  assert.deepEqual(await page.getByRole("alert").allTextContents(), []);
}
