// Ollama-wire fixture acceptance of actual read-only tools and visible native output.
// This verifies production wiring, not model inference or reasoning quality.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { lstat, readFile, realpath, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const FILE = "QA_REACT_CONTEXT.py";
const content = "# QA_VISIBLE_REACT_TARGET\nQA_REACT_ANSWER = 42\n";
export async function prepareVisibleLoopFixture(project) {
  assert(!(await lstat(project)).isSymbolicLink());
  const relative = path.relative(await realpath(os.tmpdir()), await realpath(project));
  assert(relative && !relative.startsWith("..") && !path.isAbsolute(relative) && path.basename(project).startsWith("nexo-renderer-project-"));
  await writeFile(path.join(project, FILE), content, { flag: "wx" });
  return { file: FILE, project, sha256: createHash("sha256").update(content).digest("hex") };
}

export async function checkVisibleLoops({ page, expect, report, modelFixture, audit, capture }) {
  assert(modelFixture && report.reactFixture, "Visible loops require explicit model/project fixtures");
  const evidence = report.visibleLoops = { scope: "Real search/read tools, Ollama-wire fixture and packaged native UI; no inference quality claim", stats: modelFixture.stats.react };
  const eventsBefore = await page.evaluate(() => window.__nativeQa.events.length);
  await page.locator("nav.rail").getByRole("button", { name: "Inicio", exact: true }).click();
  await page.locator("nav.side-list").getByText("QA proyecto aislado", { exact: true }).click();
  // The session mode is sticky: after a review mission the next general question is still judged by the technical
  // review gate, which rejects the fixture's terse answer. Run this scenario alone (see docs/desktop-renderer-qa.md):
  // a new conversation does not inherit the QA project, so the real search_repo would not find the fixture file.
  await expect(page.locator("button.send:not(.stop)")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: /^Modo de trabajo:/u }).click();
  await page.getByRole("menuitemradio", { name: /^Automático/u }).click();
  await page.locator("textarea.cmp-input").fill("QA_VISIBLE_REACT QA_VISIBLE_REACT_TARGET: necesito una conclusión técnica con evidencia del proyecto. Usa search_repo y después read_file antes de dar la respuesta numérica.");
  await page.locator("button.send:not(.stop)").click();
  const replies = page.locator(".cv-item:has(.cv-turn-user)").last().locator("xpath=following-sibling::*");
  await expect.poll(async () => (await replies.allTextContents()).join("\n"), { timeout: 60_000 }).toContain("QA_VISIBLE_REACT_DONE");
  const tools = await page.evaluate((start) => window.__nativeQa.events.slice(start).filter((event) => event.type === "tool.result"), eventsBefore);
  assert(tools.some((event) => event.tool === "search_repo" && event.status === "ok"), "No actual successful search_repo result");
  assert(tools.some((event) => event.tool === "read_file" && event.status === "ok"), "No actual successful read_file result");
  // The retrieval prepass and the native loop each run search_repo/read_file, so several results can be visible.
  await expect(replies.getByTestId("tool-result").getByRole("button", { name: /search_repo/u }).first()).toBeVisible();
  await expect(replies.getByTestId("tool-result").getByRole("button", { name: /read_file/u }).first()).toBeVisible();
  assert.deepEqual(modelFixture.stats.react.calls, ["search_repo", "read_file"]);
  assert(modelFixture.stats.react.verified, "Fixture did not receive both real tool observations");
  assert.equal(createHash("sha256").update(await readFile(path.join(report.reactFixture.project, FILE))).digest("hex"), report.reactFixture.sha256, "Read-only loop modified its file");
  await audit("visible-react-loop-light");
  await capture("desktop-visible-react-loop.png");
  evidence.tools = tools;
  report.checks.push("visible ReAct: native prompt runs search_repo then read_file, returns both real observations to Ollama adapter and displays the verified answer without modifying the project");
}
