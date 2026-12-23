// Renderer integration on the existing mock surface; runtime covered by Python tests.
import { expect, test } from "@playwright/test";
import type { BridgeEvent } from "../src/shared/protocol";
import type { NexoBridgeApi } from "../src/renderer/bridge";

test("Plan reaches extras, receives bounded live output and unsubscribes on tab exit", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("nexo.desktop.prefs.v1", JSON.stringify({ motion: "reduced", firstRunDismissed: true })));
  await page.goto("/mock.html");
  await page.getByTitle("Subir la cobertura de la CLI", { exact: true }).click();
  await page.evaluate(() => {
    const surface = window as unknown as { nexo: NexoBridgeApi; __demo: { store: { setState(value: unknown): void } }; __a2: { requests: string[]; output(): void } };
    const listeners = new Set<(event: BridgeEvent) => void>();
    const send = (event: unknown) => { for (const fn of [...listeners]) fn(event as BridgeEvent); };
    const original = surface.nexo.onEvent;
    let stream = "";
    let conversation = "";
    const requests: string[] = [];
    surface.nexo.onEvent = (fn) => { listeners.add(fn); const off = original(fn); return () => { listeners.delete(fn); off(); }; };
    surface.nexo.requestView = (conversationId, kind, id, args = {}) => {
      requests.push(kind);
      queueMicrotask(() => {
        if (kind === "proc.subscribe" || kind === "proc.unsubscribe") {
          stream = String(args.stream_id); conversation = conversationId;
          send({ type: "proc.stream.status", conversation_id: conversationId, id, stream_id: stream, active: kind === "proc.subscribe" });
          return;
        }
        const type = kind === "proc.list" ? "processes" : kind === "patch.list" ? "patches" : "subagents";
        send({ type: "mission.extras.snapshot", conversation_id: conversationId, id, extras: { kind: type, available: true, reason: null, truncated: false, job_id: null,
          rows: type === "processes" ? [{ id: "proc_1", command: "python --version", state: "running", exit_code: null, log_tail: "snapshot\n" }] : [] } });
      });
      return id!;
    };
    surface.__a2 = { requests, output: () => send({ type: "proc.output", conversation_id: conversation, stream_id: stream, proc_id: "proc_1", sequence: 1, lines: ["live-output\n", "x".repeat(1000)], dropped: 4, state: "failed", exit_code: 3 }) };
    surface.__demo.store.setState({ capabilities: { features: { mission_extras: 1, process_output: 1 } }, sidecarState: "ready" });
  });
  await page.keyboard.press("Control+p");
  await page.getByRole("button", { name: "Plan", exact: true }).click();
  await expect(page.getByText("Salida en vivo conectada")).toBeVisible();
  await expect(page.getByText("python --version", { exact: true })).toBeVisible();
  await page.evaluate(() => (window as unknown as { __a2: { output(): void } }).__a2.output());
  await page.getByText("Leer salida en vivo", { exact: true }).click();
  await expect(page.getByText(/live-output/)).toBeVisible();
  await expect(page.getByText("Código de salida 3", { exact: true })).toBeVisible();
  await expect(page.getByText(/4 líneas recortadas/)).toBeVisible();
  const overflow = await page.locator(".mx-card pre").evaluateAll((nodes) => nodes.some((node) => node.getBoundingClientRect().right > window.innerWidth));
  expect(overflow).toBe(false);
  await page.getByRole("button", { name: "Terminal", exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __a2: { requests: string[] } }).__a2.requests.includes("proc.unsubscribe"))).toBe(true);
});
