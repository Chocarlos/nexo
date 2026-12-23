import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent } from "../../../shared/protocol";
import type { NexoBridgeApi } from "../../bridge";
import { setLanguage } from "../../i18n";
import { useNexoStore } from "../../store";
import { RuntimeMissionExtras } from "./RuntimeMissionExtras";
import * as reports from "../missionCatalogRuntime";

let listeners: Set<(event: BridgeEvent) => void>;
const emit = (event: unknown) => { for (const receive of [...listeners]) receive(event as BridgeEvent); };
const meta = { available: true, reason: null, truncated: false, job_id: "job_real" };
let request: ReturnType<typeof vi.fn>;
beforeEach(() => {
  setLanguage("es");
  listeners = new Set();
  request = vi.fn((conversationId, kind, id) => {
    const data = kind === "mission.subagents.get" ? { ...meta, kind: "subagents", rows: [
      { task_id: "sub_1", role: "auditor-real", state: "blocked", summary: "resultado registrado", proposed_patch: false },
    ] } : kind === "proc.list" ? { ...meta, kind: "processes", rows: [
      { id: "proc_1", command: "python --version", state: "failed", exit_code: 3 },
    ] } : { ...meta, kind: "patches", rows: [
      { patch_id: "patch_real", applied_at: "2026-10-24", file_count: 2, validation: "pending", rollback_status: "rollback_failed" },
    ] };
    queueMicrotask(() => emit(kind === "mission.report.get"
      ? { type: "mission.report", conversation_id: conversationId, id, report: { filename: "nexo-mission-mission_0123456789ab.md", content: "# Resumen acreditado", truncated: false } }
      : { type: "mission.extras.snapshot", conversation_id: conversationId, id, extras: data }));
    return id;
  });
  const bridge = { requestView: request, onEvent: (fn: (event: BridgeEvent) => void) => { listeners.add(fn); return () => listeners.delete(fn); }, onSidecarState: () => () => {} } as unknown as NexoBridgeApi;
  vi.stubGlobal("nexo", bridge);
  useNexoStore.setState({ sidecarState: "ready", capabilities: { features: { mission_extras: 1, mission_catalog: 1 } }, commands: [] });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

function enableOutput() {
  const original = request.getMockImplementation() as (...args: unknown[]) => unknown;
  request.mockImplementation((conversationId, kind, id, args) => {
    if (kind === "proc.subscribe" || kind === "proc.unsubscribe") {
      queueMicrotask(() => emit({ type: "proc.stream.status", conversation_id: conversationId, id, stream_id: args.stream_id, active: kind === "proc.subscribe" }));
      return id;
    }
    return original(conversationId, kind, id, args);
  });
  useNexoStore.setState({ capabilities: { features: { mission_extras: 1, process_output: 1 } } });
}
function live(streamId: string, sequence: number, lines = ["live line\n"], changes = {}) {
  emit({ type: "proc.output", conversation_id: "a", stream_id: streamId, proc_id: "proc_1", sequence, lines, dropped: 0, state: "running", exit_code: null, ...changes });
}

it("renders correlated live output and terminal status, rejects replay, and unsubscribes on unmount", async () => {
  enableOutput();
  const view = render(<RuntimeMissionExtras conversationId="a" />);
  await screen.findByText("Salida en vivo conectada");
  await screen.findByText("python --version");
  const stream = request.mock.calls.find((call) => call[1] === "proc.subscribe")![3].stream_id;
  await act(async () => {
    live(stream, 1);
    live(stream, 1, ["REPLAY"]);
    live("wrong", 9, ["WRONG_STREAM"]);
    live(stream, 9, ["WRONG_OWNER"], { conversation_id: "b" });
    live(stream, 2, ["last line\n"], { state: "cancelled", exit_code: -9, dropped: 2 });
  });
  expect(screen.getByText(/live line\s+last line/)).toBeTruthy();
  expect(screen.getByText("Cancelado")).toBeTruthy();
  expect(screen.getByText("Código de salida -9")).toBeTruthy();
  expect(screen.getByText(/2 líneas recortadas/)).toBeTruthy();
  for (const bad of ["REPLAY", "WRONG_STREAM", "WRONG_OWNER"]) expect(screen.queryByText(new RegExp(bad))).toBeNull();
  view.unmount();
  expect(request).toHaveBeenCalledWith("a", "proc.unsubscribe", expect.any(String), { stream_id: stream });
  expect(listeners.size).toBe(0);
});

it("bounds renderer output and clears it on scope and conversation changes", async () => {
  enableOutput();
  const view = render(<RuntimeMissionExtras conversationId="a" />);
  await screen.findByText("Salida en vivo conectada");
  const stream = request.mock.calls.find((call) => call[1] === "proc.subscribe")![3].stream_id;
  await act(async () => { for (let i = 1; i <= 120; i++) live(stream, i, [`line-${i}\n`]); });
  const log = screen.getByText(/line-120/);
  expect(log.textContent?.length).toBeLessThanOrEqual(8000);
  expect(log.textContent).not.toContain("line-40\n");
  expect(screen.getByText(/40 líneas recortadas/)).toBeTruthy();
  await act(async () => emit({ type: "conversation.scope", conversation_id: "a" }));
  expect(screen.queryByText(/line-120/)).toBeNull();
  await waitFor(() => expect(request.mock.calls.filter((call) => call[1] === "proc.subscribe")).toHaveLength(2));
  const newer = request.mock.calls.filter((call) => call[1] === "proc.subscribe").at(-1)![3].stream_id;
  expect(newer).not.toBe(stream);
  await act(async () => live(stream, 1000, ["OLD_SCOPE"]));
  expect(screen.queryByText("OLD_SCOPE")).toBeNull();
  view.rerender(<RuntimeMissionExtras conversationId="b" />);
  expect(request).toHaveBeenCalledWith("a", "proc.unsubscribe", expect.any(String), { stream_id: newer });
});

it("labels snapshot fallback after stream failure and removes the backend subscription", async () => {
  enableOutput();
  const original = request.getMockImplementation() as (...args: unknown[]) => unknown;
  request.mockImplementation((conversationId, kind, id, args) => {
    if (kind === "proc.subscribe") {
      queueMicrotask(() => emit({ type: "error", conversation_id: conversationId, id, message: "unavailable" }));
      return id;
    }
    return original(conversationId, kind, id, args);
  });
  render(<RuntimeMissionExtras conversationId="a" />);
  expect(await screen.findByText(/No se pudo conectar la salida en vivo/)).toBeTruthy();
  expect(await screen.findByText("python --version")).toBeTruthy();
  expect(request.mock.calls.some((call) => call[1] === "proc.unsubscribe")).toBe(true);
});

it("Plan loads actual states and report without executing commands or inventing report files", async () => {
  const save = vi.spyOn(reports, "saveMissionReport").mockImplementation(() => {});
  render(<RuntimeMissionExtras conversationId="a" missionId="mission_0123456789ab" />);
  expect(await screen.findByText("auditor-real")).toBeTruthy();
  expect(screen.getByText("Bloqueado")).toBeTruthy();
  expect(screen.getByText("Fallido")).toBeTruthy();
  expect(screen.getByText("Código de salida 3")).toBeTruthy();
  expect(screen.getByText("Validación pendiente")).toBeTruthy();
  expect(screen.getByText("Reversión fallida")).toBeTruthy();
  expect(await screen.findByText("# Resumen acreditado")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Descargar resumen Markdown" }));
  expect(save).toHaveBeenCalledWith({ filename: "nexo-mission-mission_0123456789ab.md", content: "# Resumen acreditado", truncated: false });
  save.mockRestore();
  expect(screen.queryByText("report.json")).toBeNull();
  expect(screen.queryByRole("button", { name: /Detener/ })).toBeNull();
  expect(request.mock.calls.map((call) => call[1]).sort()).toEqual(["mission.report.get", "mission.subagents.get", "patch.list", "proc.list"]);
  // The mounted panel keeps one scope listener; request listeners are removed.
  await waitFor(() => expect(listeners.size).toBe(1));
});

it("reports read errors without keeping stale successful rows", async () => {
  render(<RuntimeMissionExtras conversationId="a" />);
  await screen.findByText("auditor-real");
  await waitFor(() => expect((screen.getByRole("button", { name: "Actualizar datos" }) as HTMLButtonElement).disabled).toBe(false));
  request.mockImplementation((conversationId, _kind, id) => {
    queueMicrotask(() => emit({ type: "error", conversation_id: conversationId, id, message: "read failed" }));
    return id;
  });
  fireEvent.click(screen.getByRole("button", { name: "Actualizar datos" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("auditor-real")).toBeNull();
});

it("refreshes explicitly and stops polling and listeners when unmounted", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const view = render(<RuntimeMissionExtras conversationId="a" />);
  await screen.findByText("auditor-real");
  await waitFor(() => expect((screen.getByRole("button", { name: "Actualizar datos" }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "Actualizar datos" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(6));
  view.unmount();
  await act(async () => { vi.advanceTimersByTime(30_000); });
  expect(request).toHaveBeenCalledTimes(6);
  expect(listeners.size).toBe(0);
});

it("does not request unsupported features", () => {
  useNexoStore.setState({ capabilities: { features: {} } });
  render(<RuntimeMissionExtras conversationId="a" />);
  expect(request).not.toHaveBeenCalled();
  expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
});

it("finishes loading honestly when a legacy bridge has no requestView", async () => {
  vi.stubGlobal("nexo", undefined);
  render(<RuntimeMissionExtras conversationId="a" />);
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByRole("status")).toBeNull();
});

it("does not display one conversation's results after switching, and rejects crossed replies", async () => {
  const view = render(<RuntimeMissionExtras conversationId="a" />);
  await screen.findByText("auditor-real");
  request.mockImplementation((_conversationId, _kind, id) => id);
  view.rerender(<RuntimeMissionExtras conversationId="b" />);
  expect(screen.queryByText("auditor-real")).toBeNull();
  const call = request.mock.calls.find((entry) => entry[0] === "b" && entry[1] === "mission.subagents.get")!;
  await act(async () => emit({ type: "mission.extras.snapshot", conversation_id: "a", id: call[2], extras: { ...meta, kind: "subagents", rows: [{ task_id: "x", role: "FOREIGN", state: "completed", summary: "", proposed_patch: false }] } }));
  expect(screen.queryByText("FOREIGN")).toBeNull();
  await act(async () => emit({ type: "mission.extras.snapshot", conversation_id: "b", id: call[2], extras: { ...meta, kind: "subagents", rows: [] } }));
  expect(screen.getByText("No hay resultados de subagentes registrados para esta misión.")).toBeTruthy();
});
