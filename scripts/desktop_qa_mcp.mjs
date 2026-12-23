// Outgoing MCP acceptance through the packaged Composer. No store writes or fake IPC.
import assert from "node:assert/strict";
import { lstat, readFile, realpath, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export async function prepareMcpFixture(profile, project) {
  for (const [directory, prefix] of [[profile, "nexo-renderer-profile-"], [project, "nexo-renderer-project-"]]) {
    assert(!(await lstat(directory)).isSymbolicLink(), "QA directories must not be links");
    const relative = path.relative(await realpath(os.tmpdir()), await realpath(directory));
    assert(relative && !relative.startsWith("..") && !path.isAbsolute(relative) && path.basename(directory).startsWith(prefix), "MCP fixture requires temporary QA directories");
  }
  assert.equal(await readFile(path.join(profile, ".nexo-qa-profile"), "utf8"), "native-renderer\n");
  const server = path.join(profile, "qa-mcp-server.mjs");
  const ledger = path.join(profile, "qa-mcp-ledger.jsonl");
  await writeFile(server, await readFile(new URL("./desktop_qa_mcp_server.mjs", import.meta.url)), { flag: "wx" });
  await writeFile(path.join(project, ".mcp.json"), JSON.stringify({ mcpServers: {
    nativeqa: { command: process.execPath, args: [server, ledger], disabled: false },
  } }), { flag: "wx" });
  return { ledger, server, serverName: "nativeqa", toolName: "mcp_nativeqa_echo_message" };
}

export async function checkExternalMcp({ page: initialPage, expect, report, audit, capture, restart }) {
  let page = initialPage;
  const { ledger, serverName, toolName } = report.mcpFixture;
  const evidence = report.externalMcp = { scope: "Outgoing stdio client through native Library and Inbox controls, with host-command negative replay probes; not an OS sandbox execution test." };
  const trace = async () => {
    let text;
    try { text = await readFile(ledger, "utf8"); } catch (error) { if (error.code === "ENOENT") return []; throw error; }
    return text.slice(0, text.lastIndexOf("\n") + 1).split("\n").filter(Boolean).map((line) => JSON.parse(line));
  };
  const callCount = async () => (await trace()).filter((row) => row.event === "call").length;
  const activate = async () => {
    await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
    await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
    await expect(page.locator("textarea.cmp-input")).toBeEditable({ timeout: 20_000 });
  };
  const command = async (text, response) => {
    await activate();
    await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 30_000 });
    await page.locator("textarea.cmp-input").fill(text);
    await page.locator("button.send:not(.stop)").click();
    await expect(page.locator(".cv-turn-user").last()).toContainText(text, { timeout: 30_000 });
    // A tool-result activity can follow the assistant row. Read this turn's
    // visible siblings rather than assuming the last item is its answer.
    const replies = page.locator(".cv-item:has(.cv-turn-user)").last().locator("xpath=following-sibling::*");
    const responseText = async () => (await replies.allTextContents()).join("\n");
    await expect.poll(responseText, { timeout: 30_000 }).toContain(response);
    await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 30_000 });
    return responseText();
  };
  let library = page.locator(".outgoing-mcp");
  const openLibrary = async () => {
    await page.locator("nav.rail").getByRole("button", { name: "Biblioteca: skills, plugins, extras y MCP", exact: true }).click();
    await expect(library).toContainText(serverName, { timeout: 30_000 });
  };
  const request = async (marker) => {
    await openLibrary();
    await library.getByRole("textbox", { name: "Argumentos JSON", exact: true }).fill(JSON.stringify({ text: marker }));
    const before = await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.end").length);
    await library.getByRole("button", { name: "Solicitar llamada", exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "turn.end").length), { timeout: 30_000 }).toBeGreaterThan(before);
    await activate();
    await expect(page.locator(".cv-turn-user").last()).toContainText(marker);
    // Command replies are transient UI output, not persisted chat history.
    // Listing here obtains the native id solely for negative CLI replay probes;
    // the actual decisions below must still use the native Inbox controls.
    const response = await command("/mcp approvals", marker);
    const id = response.match(/([a-zA-Z0-9_-]+)\s+\[pendiente\]\s+tool=/u)?.[1];
    assert(id, "Library request was not pending in its owning runtime");
    return id;
  };
  let pendingShot = false;
  const decide = async (operation) => {
    const before = await page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "approval.list.result").length);
    await page.locator("nav.rail").getByRole("button", { name: "Bandeja de aprobaciones", exact: true }).click();
    const inbox = page.locator("section[aria-labelledby='runtime-approvals-title']");
    await expect.poll(() => page.evaluate(() => window.__nativeQa.events.filter((e) => e.type === "approval.list.result").length), { timeout: 30_000 }).toBeGreaterThan(before);
    const row = inbox.getByRole("listitem").filter({ hasText: `Herramienta MCP externa pendiente: ${toolName}` });
    await expect(row).toBeVisible();
    if (!pendingShot) {
      // Evidencia de la cola poblada: la solicitud pendiente y el contador de la cola persistida, aparte de las aprobaciones de conversaciones.
      pendingShot = true;
      await expect(page.getByText(/^\+ 1 en la cola persistida$/u)).toBeVisible();
      await audit("external-mcp-inbox-pending-light");
      await capture("desktop-external-mcp-inbox-pending.png");
    }
    await row.getByRole("button", { name: "Revisar solicitud", exact: true }).click();
    const review = inbox.getByRole("region", { name: "Confirmar decisión MCP", exact: true });
    await expect(review).toContainText("SHA-256");
    const label = operation === "approve" ? "Aprobar" : "Rechazar";
    await review.getByRole("button", { name: label, exact: true }).click();
    const dialog = page.getByRole("alertdialog", { name: "Confirmar decisión MCP", exact: true });
    await expect(dialog.getByRole("button", { name: label, exact: true })).toBeDisabled();
    await audit(`external-mcp-${operation}-confirmation-light`);
    await dialog.getByRole("textbox").fill(`mcp ${toolName}`);
    await dialog.getByRole("button", { name: label, exact: true }).click();
    await expect(inbox).toContainText(operation === "approve" ? "Solicitud MCP aprobada para un uso" : "Solicitud MCP rechazada", { timeout: 30_000 });
    await expect(row).toHaveCount(0);
    return inbox;
  };
  const dead = (pid) => { try { process.kill(pid, 0); return false; } catch (error) { if (error.code === "ESRCH") return true; throw error; } };
  try {
    assert.deepEqual(await trace(), [], "Opening the project unexpectedly started an external MCP process");
    await command("/mcp servers", `${serverName}: habilitado`);
    assert.deepEqual(await trace(), [], "Listing MCP servers started a process");
    report.checks.push("external MCP: .mcp.json discovery and listing do not start the configured stdio server");

    await openLibrary();
    assert.deepEqual(await trace(), [], "Reading the Library started an MCP process");
    await audit("external-mcp-library-disconnected-light");
    await capture("desktop-external-mcp-library-disconnected.png");
    const connectUi = async () => {
      await openLibrary();
      await library.getByRole("button", { name: `Conectar ${serverName}`, exact: true }).click();
      const connectDialog = page.getByRole("alertdialog", { name: "Confirmar conexión MCP", exact: true });
      await expect(connectDialog).toContainText("SHA-256");
      await expect(connectDialog.getByRole("button", { name: `Conectar ${serverName}`, exact: true })).toBeDisabled();
      await audit("external-mcp-connect-confirmation-light");
      await connectDialog.getByRole("textbox").fill(`conectar ${serverName}`);
      await connectDialog.getByRole("button", { name: `Conectar ${serverName}`, exact: true }).click();
      await expect.poll(async () => (await trace()).some((row) => row.event === "initialized"), { timeout: 10_000 }).toBe(true);
      await expect(library.getByRole("button", { name: `Desconectar ${serverName}`, exact: true })).toBeVisible({ timeout: 30_000 });
      await expect(library).toContainText(toolName);
    };
    await connectUi();
    assert.equal(await callCount(), 0, "Discovery invoked an external tool");
    report.checks.push("external MCP: native Library typed confirmation starts Node stdio, negotiates initialize/tools and exposes the real tool without calling it");

    const denied = await request("QA_DENIED");
    assert.equal(await callCount(), 0, "Unapproved MCP request reached the external tool");
    await decide("reject");
    await command(`/mcp approve ${denied}`, "No se pudo aprobar");
    assert.equal(await callCount(), 0, "Denied or replayed approval executed the tool");
    report.checks.push("external MCP: Library call appears in Inbox; native typed rejection and replay cause zero remote invocations");

    const approved = await request("QA_APPROVED");
    assert.equal(await callCount(), 0);
    const inbox = await decide("approve");
    await expect(inbox).toContainText("QA_MCP_RESULT QA_APPROVED");
    await expect.poll(callCount, { timeout: 10_000 }).toBe(1);
    await audit("external-mcp-inbox-approved-light");
    await capture("desktop-external-mcp-inbox-approved.png");
    await command(`/mcp approve ${approved}`, "No se pudo aprobar");
    assert.equal(await callCount(), 1, "One-use outgoing MCP approval was replayed");
    report.checks.push("external MCP: native Inbox typed approval executes exactly once and displays the real stdio result; replay cannot execute again");

    const revoked = await request("QA_REVOKED");
    await openLibrary();
    await library.getByRole("button", { name: `Desconectar ${serverName}`, exact: true }).click();
    await expect(library.getByRole("button", { name: `Conectar ${serverName}`, exact: true })).toBeVisible({ timeout: 30_000 });
    const pids = (await trace()).filter((row) => row.event === "started").map((row) => row.pid);
    assert.equal(pids.length, 1, "Expected one explicitly launched MCP fixture process");
    await expect.poll(() => pids.every(dead), { timeout: 10_000 }).toBe(true);
    await command(`/mcp approve ${revoked}`, "No se pudo aprobar");
    await command("/mcp approvals", "Sin approvals MCP pendientes.");
    assert.equal(await callCount(), 1, "Disconnect/revoked approval executed the external tool");
    evidence.pids = pids;
    evidence.approvalIds = { denied, approved, revoked };
    evidence.cleanup = "explicit disconnect closed the fixture process and revoked outstanding approval";
    if (restart) {
      await connectUi();
      const closedPending = await request("QA_CLOSE_REVOKED");
      const aliveBefore = (await trace()).filter((row) => row.event === "started").map((row) => row.pid);
      assert.equal(aliveBefore.length, 2);
      const relaunched = await restart();
      page = relaunched.page;
      library = page.locator(".outgoing-mcp");
      await expect.poll(() => aliveBefore.every(dead), { timeout: 10_000 }).toBe(true);
      await command("/mcp approvals", "Sin approvals MCP pendientes.");
      await openLibrary();
      await expect(library.getByRole("button", { name: `Conectar ${serverName}`, exact: true })).toBeVisible();
      assert.equal((await trace()).filter((row) => row.event === "started").length, 2, "Restart auto-started a configured MCP process");
      assert.equal(await callCount(), 1, "Shutdown executed an unapproved pending call");
      evidence.approvalIds.closed = closedPending;
      evidence.pids = aliveBefore;
      evidence.nativeRestart = { previousPid: relaunched.previousPid, pid: relaunched.pid };
      evidence.cleanup = "explicit disconnect and native app shutdown both closed real stdio children and revoked pending approvals";
      report.checks.push("external MCP: closing the native app with a connected server revokes its pending call and ends the child; restart neither restores authority nor auto-starts it");
    }

    report.checks.push("external MCP: disconnect revokes the outstanding request and the actual stdio child exits without another tool call");
  } finally {
    evidence.trace = await trace();
    evidence.ledger = ledger;
  }
}
