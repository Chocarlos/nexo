import { Blob as NodeBlob } from "node:buffer";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  listeners: new Map<string, (event: unknown, payload?: unknown) => void>(),
  handles: new Map<string, (event: unknown, payload?: unknown) => unknown>(),
}));
vi.mock("electron", () => ({
  BrowserWindow: { getFocusedWindow: () => null }, app: { getPath: () => os.tmpdir(), getVersion: () => "0.1.0" },
  clipboard: { read: async () => [] },
  dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }) },
  ipcMain: {
    on: (channel: string, listener: (event: unknown, payload?: unknown) => void) => mocks.listeners.set(channel, listener),
    removeListener: (channel: string) => mocks.listeners.delete(channel),
    handle: (channel: string, listener: (event: unknown, payload?: unknown) => unknown) => mocks.handles.set(channel, listener),
    removeHandler: (channel: string) => mocks.handles.delete(channel),
  },
}));

import type { AttachmentRef, BridgeEvent, BridgeRequest } from "../shared/protocol";
import { MAX_CONVERSATION_ID_LENGTH, MAX_EXTRACTION_CORRECTION_CHARS } from "../shared/protocol";
import type { Sidecar } from "./sidecar";
import { IPC, readClipboardPng, registerIpcMain, validateStagePaths, waitForAttachmentResult, waitForAttachmentThumbnail } from "./ipc";
import { releaseTarget } from "./releaseChannel";

class FakeSidecar extends EventEmitter {
  state = "ready" as const;
  status = { state: "ready" as const, reason: null, attempt: 0 };
  lastReadyEvent: BridgeEvent | null = null;
  recentLogEvents = [];
  sent: BridgeRequest[] = [];
  send(request: BridgeRequest): void { this.sent.push(request); }
}
const asSidecar = (fake: FakeSidecar): Sidecar => fake as unknown as Sidecar;
const event = () => { const sender = { mainFrame: {}, send: vi.fn(), isDestroyed: () => false }; return { sender, senderFrame: sender.mainFrame }; };
const attachment = (conversationId: string): AttachmentRef => ({ attachment_id: "att", conversation_id: conversationId, display_name: "x.bin", mime_type: "application/octet-stream", size_bytes: 1, sha256: "a".repeat(64), source: "drop", extraction_status: "ready", created_at: "2026-01-01T00:00:00Z" });
const acknowledgeStage = (fake: FakeSidecar, conversationId: string, requestId: string, serverOperationId: string): void => {
  fake.emit("event", { type: "ack", id: requestId, conversation_id: conversationId, operation_id: serverOperationId } satisfies BridgeEvent);
};

describe("IPC seguro 0.5", () => {
  it("process streams accept only a bounded stream identity", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    for (const kind of ["proc.subscribe", "proc.unsubscribe"]) send(trusted, { conversationId: "a", kind, requestId: kind, args: { stream_id: "stream-a" } });
    expect(fake.sent).toEqual(["proc.subscribe", "proc.unsubscribe"].map((kind) => ({ type: kind, id: kind, conversation_id: "a", stream_id: "stream-a" })));
    for (const args of [{ stream_id: "../" }, { stream_id: "x".repeat(65) }, { stream_id: "ok", approved: true }, {}]) send(trusted, { conversationId: "a", kind: "proc.subscribe", requestId: "bad", args });
    expect(fake.sent).toHaveLength(2);
    registration.dispose();
  });
  it("cloud.policy conserva proyecto, consentimiento e id y rechaza autoridad extra", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.cloudPolicy)!;
    const args = { enabled: true, consent_version: "current", project_id: "a".repeat(24), prepare: true };
    send(trusted, { conversationId: "c", kind: "cloud.policy.set", args, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "cloud.policy.set", conversation_id: "c", id: "own", ...args }]);
    for (const bad of [{ ...args, enabled: "yes" }, { ...args, consent_version: null }, { ...args, project_id: "../other" }, { ...args, approved: true }]) send(trusted, { conversationId: "c", kind: "cloud.policy.set", args: bad, requestId: "bad" });
    expect(fake.sent).toHaveLength(1);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("isolation conserva los campos validados y rechaza autoridad extra o valores fuera de rango", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.isolation)!;
    send(trusted, { conversationId: "c", kind: "isolation.get", args: {}, requestId: "read" });
    const args = { mode: "strict", provider: "docker", image: "python:3.12-slim", memory: "2g", cpus: "2", pids_limit: 256, session: "persistent", host_on_approval: true, prepare: true };
    send(trusted, { conversationId: "c", kind: "isolation.set", args, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "isolation.get", conversation_id: "c", id: "read" }, { type: "isolation.set", conversation_id: "c", id: "own", ...args }]);
    const bads = [{}, { mode: "paranoico" }, { provider: "firecracker" }, { session: "eterna" }, { image: "" }, { image: "x\n" }, { memory: "m".repeat(21) }, { cpus: 2 }, { pids_limit: 5 }, { pids_limit: 40000 }, { pids_limit: "256" }, { host_on_approval: "yes" }, { host_on_approval: 1 }, { mode: "auto", approved: true }];
    for (const bad of bads) send(trusted, { conversationId: "c", kind: "isolation.set", args: bad, requestId: "bad" });
    send(trusted, { conversationId: "c", kind: "isolation.get", args: { mode: "auto" }, requestId: "bad" });
    send(trusted, { conversationId: "c", kind: "isolation.reset", args: {}, requestId: "bad" });
    expect(fake.sent).toHaveLength(2);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("valida enfoque persistente y mantiene identidad sin aceptar permisos", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.responseMode)!;
    send(trusted, { conversationId: "c", kind: "mode.set", args: { control: "pinned", mode: "revision" }, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "mode.set", id: "own", conversation_id: "c", control: "pinned", mode: "revision" }]);
    for (const args of [{ control: "pinned", mode: "PLAN" }, { control: "auto", approved: true }, { control: true }]) {
      send(trusted, { conversationId: "c", kind: "mode.set", args, requestId: "bad" });
    }
    expect(fake.sent).toHaveLength(1);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("pregunta al grafo conserva seleccion y rechaza una identidad de nodo invalida", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.graph)!;
    send(trusted, { conversationId: "c", kind: "graph.ask", args: { question: "impacto", selected_id: "app.py::entry" }, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "graph.ask", id: "own", conversation_id: "c", question: "impacto", selected_id: "app.py::entry" }]);
    send(trusted, { conversationId: "c", kind: "graph.ask", args: { question: "impacto", selected_id: false }, requestId: "bad" });
    expect(fake.sent).toHaveLength(1);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("grafo: conserva identidad y rechaza argumentos no contratados", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.graph)!;
    send(trusted, { conversationId: "c", kind: "graph.impact", args: { paths: ["app.py"] }, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "graph.impact", id: "own", conversation_id: "c", paths: ["app.py"] }]);
    send(trusted, { conversationId: "c", kind: "graph.get", args: { approved: true } });
    send(trusted, { conversationId: "c", kind: "graph.get", args: { max_nodes: true } });
    send(trusted, { conversationId: "c", kind: "__proto__", args: {} });
    expect(fake.sent).toHaveLength(1);
    registration.dispose();
  });
  it("biblioteca y diagnostico: argumentos acotados por tipo", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    send(trusted, { conversationId: "c", kind: "library.skill.set", args: { skill_id: "code-review", enabled: false }, requestId: "s" });
    send(trusted, { conversationId: "c", kind: "diagnostics.run", args: { check: "product" }, requestId: "d" });
    expect(fake.sent).toEqual([
      { type: "library.skill.set", id: "s", conversation_id: "c", skill_id: "code-review", enabled: false },
      { type: "diagnostics.run", id: "d", conversation_id: "c", check: "product" },
    ]);
    for (const [kind, args] of [["library.skill.set", { skill_id: "../x", enabled: true }], ["library.skill.set", { skill_id: "a", enabled: "no" }], ["diagnostics.run", { check: "rm -rf" }], ["diagnostics.get", { x: 1 }]] as const) {
      send(trusted, { conversationId: "c", kind, args, requestId: "bad" });
    }
    expect(fake.sent).toHaveLength(2);
    registration.dispose();
  });
  it("vistas: solo memory.get y observability.get, sin argumentos", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    send(trusted, { conversationId: "c", kind: "memory.get", args: {}, requestId: "m" });
    send(trusted, { conversationId: "c", kind: "observability.get", args: {}, requestId: "o" });
    expect(fake.sent).toEqual([{ type: "memory.get", id: "m", conversation_id: "c" }, { type: "observability.get", id: "o", conversation_id: "c" }]);
    send(trusted, { conversationId: "c", kind: "memory.get", args: { path: "/etc" }, requestId: "bad" });
    send(trusted, { conversationId: "c", kind: "tool.run", args: {}, requestId: "bad" });
    expect(fake.sent).toHaveLength(2);
    registration.dispose();
  });
  it("biblioteca: instalar solo con ruta del dialogo nativo; retirar y confirmar con argumentos acotados", async () => {
    const electron = await import("electron");
    const dialog = vi.spyOn(electron.dialog, "showOpenDialog");
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const pick = mocks.handles.get(IPC.pickLibraryPackage)!;
    dialog.mockResolvedValueOnce({ canceled: true, filePaths: [] });
    expect(await pick(trusted, { conversationId: "c", kind: "skill", requestId: "p0" })).toBeNull();
    dialog.mockResolvedValueOnce({ canceled: false, filePaths: ["C:/Descargas/skill.zip"] });
    expect(await pick(trusted, { conversationId: "c", kind: "skill", requestId: "p1" })).toBe(true);
    expect(dialog.mock.calls.at(-1)?.at(-1)).toMatchObject({ properties: ["openFile"], filters: [{ name: "ZIP", extensions: ["zip"] }] });
    dialog.mockResolvedValueOnce({ canceled: false, filePaths: ["C:/Descargas/plugin.zip"] });
    expect(await pick(trusted, { conversationId: "c", kind: "plugin", requestId: "p2" })).toBe(true);
    await expect(pick(trusted, { conversationId: "c", kind: "unknown", requestId: "p2bad" })).rejects.toThrow();
    await expect(pick(trusted, { conversationId: "c", kind: "skill", requestId: "p3", archivePath: "/etc" })).rejects.toThrow();
    const send = mocks.listeners.get(IPC.view)!;
    send(trusted, { conversationId: "c", kind: "library.action.prepare", args: { action: "remove_skill", item_id: "mi-skill" }, requestId: "r" });
    send(trusted, { conversationId: "c", kind: "library.action.commit", args: { approval_id: "g", confirmation_token: "remove_skill mi-skill", approved: true }, requestId: "k" });
    expect(fake.sent).toEqual([
      { type: "library.action.prepare", conversation_id: "c", id: "p1", action: "install_skill", archive_path: "C:/Descargas/skill.zip" },
      { type: "library.action.prepare", conversation_id: "c", id: "p2", action: "install_plugin", archive_path: "C:/Descargas/plugin.zip" },
      { type: "library.action.prepare", id: "r", conversation_id: "c", action: "remove_skill", item_id: "mi-skill" },
      { type: "library.action.commit", id: "k", conversation_id: "c", approval_id: "g", confirmation_token: "remove_skill mi-skill", approved: true },
    ]);
    for (const args of [{ action: "install_skill", archive_path: "/etc/x.zip" }, { action: "remove_skill", item_id: "../x" }, { action: "remove_skill", item_id: "a", archive_path: "/x" }]) send(trusted, { conversationId: "c", kind: "library.action.prepare", args, requestId: "bad" });
    for (const args of [{ approval_id: "g", confirmation_token: "x", approved: "si" }, { approval_id: "", confirmation_token: "x", approved: true }, { approval_id: "g", confirmation_token: "x", approved: true, item_id: "a" }]) send(trusted, { conversationId: "c", kind: "library.action.commit", args, requestId: "bad" });
    expect(fake.sent).toHaveLength(4);
    dialog.mockRestore();
    registration.dispose();
  });
  it("canal de actualizaciones: destino y version los fija main, la carpeta sale del dialogo nativo", async () => {
    const electron = await import("electron");
    const dialog = vi.spyOn(electron.dialog, "showOpenDialog");
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    const pick = mocks.handles.get(IPC.pickReleaseDownload)!;
    const target = releaseTarget(process.platform, process.arch);
    send(trusted, { conversationId: "c", kind: "release.channel", args: { operation: "check", repository: "owner/nexo" }, requestId: "chk" });
    send(trusted, { conversationId: "c", kind: "release.channel", args: { operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: true }, requestId: "dl" });
    expect(fake.sent).toEqual([
      ...(target ? [{ type: "release.channel", conversation_id: "c", id: "chk", operation: "check", repository: "owner/nexo", target, current_version: "0.1.0" }] : []),
      { type: "release.channel", conversation_id: "c", id: "dl", operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: true },
    ]);
    const sent = fake.sent.length;
    // El renderer no puede elegir destino, version, carpeta, URL ni la operacion interna.
    for (const args of [
      { operation: "check", repository: "owner/nexo", target: "linux-x64" }, { operation: "check", repository: "owner/nexo", current_version: "9.9.9" },
      { operation: "check", repository: "owner/nexo", output_dir: "C:/x" }, { operation: "check", repository: "../nexo" }, { operation: "check" },
      { operation: "prepare_download", output_dir: "C:/Windows" }, { operation: "download", approval_id: "g", confirmation_token: "t", approved: true, download_url: "https://github.com/x" },
      { operation: "download", approval_id: "g", confirmation_token: "t" },
    ]) send(trusted, { conversationId: "c", kind: "release.channel", args, requestId: "bad" });
    expect(fake.sent).toHaveLength(sent);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    dialog.mockResolvedValueOnce({ canceled: true, filePaths: [] });
    expect(await pick(trusted, { conversationId: "c", requestId: "p0" })).toBeNull();
    dialog.mockResolvedValueOnce({ canceled: false, filePaths: ["C:/Descargas"] });
    expect(await pick(trusted, { conversationId: "c", requestId: "p1" })).toBe(true);
    expect(dialog.mock.calls.at(-1)?.at(-1)).toMatchObject({ properties: ["openDirectory", "createDirectory"] });
    expect(fake.sent.at(-1)).toEqual({ type: "release.channel", conversation_id: "c", id: "p1", operation: "prepare_download", output_dir: "C:/Descargas" });
    await expect(pick(trusted, { conversationId: "c", requestId: "p2", outputDir: "C:/Windows" })).rejects.toThrow();
    await expect(pick(trusted, { conversationId: "c", requestId: "bad id" })).rejects.toThrow();
    expect(fake.sent).toHaveLength(sent + 1);
    dialog.mockRestore();
    registration.dispose();
  });
  it("extras de mision: solo lectores conocidos y sin autoridad adicional", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    for (const kind of ["mission.subagents.get", "proc.list", "patch.list"]) send(trusted, { conversationId: "c", kind, args: {}, requestId: kind });
    send(trusted, { conversationId: "c", kind: "mission.subagents.get", args: { mission_id: "mission_0123456789ab" }, requestId: "own" });
    expect(fake.sent).toHaveLength(4);
    expect(fake.sent.at(-1)).toEqual({ type: "mission.subagents.get", conversation_id: "c", id: "own", mission_id: "mission_0123456789ab" });
    for (const [kind, args] of [["proc.list", { approved: true }], ["patch.list", { path: "/" }], ["mission.subagents.get", { mission_id: "../x" }], ["mission.subagents.get", { job_id: "foreign" }]]) send(trusted, { conversationId: "c", kind, args, requestId: "bad" });
    expect(fake.sent).toHaveLength(4);
    registration.dispose();
  });
  it("catalogo de misiones: offset/limit acotados e informe por id de mision", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.view)!;
    send(trusted, { conversationId: "c", kind: "mission.list", args: { offset: 20, limit: 20 }, requestId: "l" });
    send(trusted, { conversationId: "c", kind: "mission.list", args: {}, requestId: "d" });
    send(trusted, { conversationId: "c", kind: "mission.report.get", args: { mission_id: "mission_0123456789ab" }, requestId: "r" });
    expect(fake.sent).toEqual([
      { type: "mission.list", id: "l", conversation_id: "c", offset: 20, limit: 20 },
      { type: "mission.list", id: "d", conversation_id: "c" },
      { type: "mission.report.get", id: "r", conversation_id: "c", mission_id: "mission_0123456789ab" },
    ]);
    for (const args of [{ offset: -1 }, { limit: 51 }, { limit: 1.5 }, { path: "/" }]) send(trusted, { conversationId: "c", kind: "mission.list", args, requestId: "bad" });
    for (const args of [{ mission_id: "../x" }, { mission_id: "mission_0123456789ab", path: "/" }, {}]) send(trusted, { conversationId: "c", kind: "mission.report.get", args, requestId: "bad" });
    expect(fake.sent).toHaveLength(3);
    registration.dispose();
  });
  it("mision: solo mission.get sin argumentos y con identidad propia", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.mission)!;
    send(trusted, { conversationId: "c", kind: "mission.get", args: {}, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "mission.get", id: "own", conversation_id: "c" }]);
    send(trusted, { conversationId: "c", kind: "mission.get", args: { job_id: "x" }, requestId: "bad" });
    send(trusted, { conversationId: "c", kind: "mission.cancel", args: {}, requestId: "bad" });
    expect(fake.sent).toHaveLength(1);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("revision: solo review.get sin argumentos y con identidad propia", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = mocks.listeners.get(IPC.review)!;
    send(trusted, { conversationId: "c", kind: "review.get", args: {}, requestId: "own" });
    expect(fake.sent).toEqual([{ type: "review.get", id: "own", conversation_id: "c" }]);
    send(trusted, { conversationId: "c", kind: "review.get", args: { path: "/etc" }, requestId: "bad" });
    send(trusted, { conversationId: "c", kind: "tool.run", args: {}, requestId: "bad" });
    expect(fake.sent).toHaveLength(1);
    send(trusted, { conversationId: "c", kind: "review.worktree.remove", args: { target: "feature-x" }, requestId: "plan" });
    send(trusted, { conversationId: "c", kind: "review.worktree.remove", args: { target: "feature-x", approval_id: "hgrant_1", confirmation_token: "remove feature-x" }, requestId: "run" });
    expect(fake.sent.slice(1)).toEqual([
      { type: "review.worktree.remove", id: "plan", conversation_id: "c", target: "feature-x" },
      { type: "review.worktree.remove", id: "run", conversation_id: "c", target: "feature-x", approval_id: "hgrant_1", confirmation_token: "remove feature-x" },
    ]);
    for (const args of [{ target: "x", force: true }, { target: "" }, { target: "x", approval_id: "hgrant_1" }, { target: "x", confirmation_token: "remove x" }]) {
      send(trusted, { conversationId: "c", kind: "review.worktree.remove", args, requestId: "bad" });
    }
    expect(fake.sent).toHaveLength(3);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "bad" }));
    registration.dispose();
  });
  it("un error de validacion IPC conserva el id para terminar su espera", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.graph)?.(trusted, { conversationId: "c", kind: "graph.ask", args: { question: "x".repeat(2001) }, requestId: "own" });
    expect(fake.sent).toHaveLength(0);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error", id: "own" }));
    registration.dispose();
  });
  beforeEach(() => { mocks.listeners.clear(); mocks.handles.clear(); });
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it("tema del marco: solo payload valido de origen confiable llega al main", () => {
    const applyChromeTheme = vi.fn(); const fake = new FakeSidecar();
    const sender = { mainFrame: {}, send: vi.fn(), isDestroyed: () => false };
    const registration = registerIpcMain(asSidecar(fake), { applyChromeTheme, getWebContents: () => sender as never });
    const listener = mocks.listeners.get(IPC.setChromeTheme);
    listener?.({ sender, senderFrame: sender.mainFrame }, { theme: "light" });
    expect(applyChromeTheme).toHaveBeenCalledWith("light");
    for (const bad of [{ theme: "blue" }, { theme: "dark", color: "#f00" }, null, "dark"]) listener?.({ sender, senderFrame: sender.mainFrame }, bad);
    const other = { mainFrame: {}, send: vi.fn(), isDestroyed: () => false };
    listener?.({ sender: other, senderFrame: other.mainFrame }, { theme: "dark" });
    listener?.({ sender, senderFrame: {} }, { theme: "dark" });
    expect(applyChromeTheme).toHaveBeenCalledTimes(1);
    expect(sender.send).not.toHaveBeenCalled();
    expect(fake.sent).toHaveLength(0);
    registration.dispose();
  });

  it("credenciales usan un request dedicado y no una entrada de chat", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const secret = "sk-live-123456789";
    mocks.listeners.get(IPC.setCredential)?.(trusted, { conversationId: "a", credentialName: "OPENAI_API_KEY", secret });
    expect(fake.sent.at(-1)).toEqual({
      type: "credentials.set",
      id: expect.stringMatching(/^desktop-credential-/u),
      conversation_id: "a",
      credential_name: "OPENAI_API_KEY",
      secret,
    });
    expect(fake.sent.some((request) => request.type === "chat")).toBe(false);
    expect(trusted.sender.send).not.toHaveBeenCalled();
    registration.dispose();
  });

  it("cancelacion explicita cierra la espera y el terminal tardio es inocuo", async () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake));
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "op-stage", ["C:\\internal.bin"], "drop");
    expect(fake.sent.at(-1)).toMatchObject({ type: "attachment.stage", id: "op-stage", conversation_id: "a", operation_id: "op-stage" });
    acknowledgeStage(fake, "a", "op-stage", "attachment:server-stage");
    mocks.listeners.get(IPC.cancelAttachment)?.(event(), { conversationId: "a", operationId: "attachment:server-stage" });
    expect(fake.sent.at(-1)).toEqual({ type: "attachment.cancel", id: "op-stage", conversation_id: "a", operation_id: "attachment:server-stage" });
    await expect(pending).rejects.toThrow("cancelada por el usuario");
    expect(fake.listenerCount("event")).toBe(1); expect(fake.listenerCount("state")).toBe(0);
    fake.emit("event", { type: "error", conversation_id: "a", id: "op-stage", operation_id: "attachment:server-stage", message: "copia cancelada; temporal limpiado" } satisfies BridgeEvent);
    fake.emit("event", { type: "attachment.staged", id: "op-stage", conversation_id: "a", operation_id: "attachment:server-stage", attachments: [attachment("a")] } satisfies BridgeEvent);
    expect(fake.listenerCount("event")).toBe(1); expect(fake.listenerCount("state")).toBe(0);
    registration.dispose(); expect(fake.listenerCount("event")).toBe(0);
  });

  it("una copia valida puede superar 30 segundos sin auto-cancel ni fuga", async () => {
    vi.useFakeTimers();
    const fake = new FakeSidecar();
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "slow", ["C:\\large-100mb.bin"], "drop");
    await vi.advanceTimersByTimeAsync(120_000);
    expect(fake.sent).toHaveLength(1); expect(fake.sent[0]?.type).toBe("attachment.stage");
    expect(fake.listenerCount("event")).toBe(1); expect(fake.listenerCount("state")).toBe(1);
    acknowledgeStage(fake, "a", "slow", "attachment:server-slow");
    fake.emit("event", { type: "attachment.staged", id: "slow", conversation_id: "a", operation_id: "attachment:server-slow", attachments: [attachment("a")] } satisfies BridgeEvent);
    await expect(pending).resolves.toEqual([attachment("a")]);
    expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("desconexion termina la espera sin enviar cancel y libera listeners", async () => {
    const fake = new FakeSidecar();
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "disconnect", ["C:\\large.bin"], "drop");
    fake.emit("state", "reconnecting");
    await expect(pending).rejects.toThrow("se desconecto");
    expect(fake.sent).toHaveLength(1); expect(fake.sent[0]?.type).toBe("attachment.stage");
    expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("dispose aborta una espera pendiente y libera listeners dinamicos", async () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake));
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "dispose", ["C:\\large.bin"], "drop");
    registration.dispose();
    await expect(pending).rejects.toThrow("cancelada");
    expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("cancel rechaza operacion desconocida o de otra conversacion", async () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "owned", ["C:\\large.bin"], "drop");
    mocks.listeners.get(IPC.cancelAttachment)?.(trusted, { conversationId: "b", operationId: "owned" });
    mocks.listeners.get(IPC.cancelAttachment)?.(trusted, { conversationId: "a", operationId: "unknown" });
    expect(fake.sent).toHaveLength(1);
    acknowledgeStage(fake, "a", "owned", "attachment:server-owned");
    mocks.listeners.get(IPC.cancelAttachment)?.(trusted, { conversationId: "a", operationId: "attachment:server-owned" });
    await expect(pending).rejects.toThrow("cancelada por el usuario");
    expect(fake.sent).toHaveLength(2); expect(fake.sent.at(-1)).toMatchObject({ type: "attachment.cancel", id: "owned", operation_id: "attachment:server-owned" });
    registration.dispose();
  });

  it("cancelacion previa al ACK espera el ID server-owned antes de enviar al sidecar", async () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const pending = waitForAttachmentResult(asSidecar(fake), "a", "before-ack", ["C:\\large.bin"], "drop");
    mocks.listeners.get(IPC.cancelAttachment)?.(trusted, { conversationId: "a", operationId: "before-ack" });
    expect(fake.sent).toHaveLength(1);
    acknowledgeStage(fake, "a", "before-ack", "attachment:server-before-ack");
    await expect(pending).rejects.toThrow("cancelada por el usuario");
    expect(fake.sent.at(-1)).toEqual({ type: "attachment.cancel", id: "before-ack", conversation_id: "a", operation_id: "attachment:server-before-ack" });
    registration.dispose();
  });

  it("wait duplicado no elimina el registro ni listeners del original", async () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const original = waitForAttachmentResult(asSidecar(fake), "a", "same", ["C:\\one.bin"], "drop");
    const duplicate = waitForAttachmentResult(asSidecar(fake), "a", "same", ["C:\\two.bin"], "drop");
    await expect(duplicate).rejects.toThrow("Ya existe");
    expect(fake.listenerCount("event")).toBe(2); // trackRuntime + espera original
    acknowledgeStage(fake, "a", "same", "attachment:server-same");
    mocks.listeners.get(IPC.cancelAttachment)?.(trusted, { conversationId: "a", operationId: "attachment:server-same" });
    await expect(original).rejects.toThrow("cancelada");
    expect(fake.sent.at(-1)?.type).toBe("attachment.cancel");
    registration.dispose();
  });

  it("rechaza AttachmentRef de otra conversacion y limpia la espera", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentResult(asSidecar(fake), "a", "op", ["C:\\internal.bin"], "drop", 1000);
    acknowledgeStage(fake, "a", "op", "attachment:server-op");
    fake.emit("event", { type: "attachment.staged", id: "op", conversation_id: "a", operation_id: "attachment:server-op", attachments: [attachment("b")] } satisfies BridgeEvent);
    await expect(pending).rejects.toThrow("no pertenece"); expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("terminal con AttachmentRef publico invalido rechaza sin dejar Promise colgada", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentResult(asSidecar(fake), "a", "malformed", ["C:\\internal.bin"], "drop");
    acknowledgeStage(fake, "a", "malformed", "attachment:server-malformed");
    expect(() => fake.emit("event", { type: "attachment.staged", id: "malformed", conversation_id: "a", operation_id: "attachment:server-malformed", attachments: [{ ...attachment("a"), display_name: "" }] } satisfies BridgeEvent)).not.toThrow();
    await expect(pending).rejects.toThrow("AttachmentRef publico invalido");
    expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("publicAttachment falla cerrado y nunca convierte corrupcion a size 0", async () => {
    const corruptions: Array<Partial<AttachmentRef>> = [
      { size_bytes: Number.NaN }, { size_bytes: Number.POSITIVE_INFINITY }, { size_bytes: 1.5 }, { size_bytes: -1 },
      { sha256: "a" }, { display_name: "C:\\private.bin" }, { display_name: "/home/private.bin" }, { display_name: "safe\u202E.bin" },
      { mime_type: "text/plain; charset=utf-8" }, { extraction_status: "Ready" }, { created_at: "now" },
    ];
    for (const [index, corruption] of corruptions.entries()) {
      const fake = new FakeSidecar(); const operationId = `bad-${index}`;
      const pending = waitForAttachmentResult(asSidecar(fake), "a", operationId, ["C:\\internal.bin"], "drop");
      const serverOperationId = `attachment:server-bad-${index}`;
      acknowledgeStage(fake, "a", operationId, serverOperationId);
      fake.emit("event", { type: "attachment.staged", id: operationId, conversation_id: "a", operation_id: serverOperationId, attachments: [{ ...attachment("a"), ...corruption }] } satisfies BridgeEvent);
      await expect(pending).rejects.toThrow("AttachmentRef publico invalido");
      expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
    }
  });

  it("stage batch envia items con source interno y resuelve multiples refs publicas", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentResult(asSidecar(fake), "a", "batch", ["C:\\one.bin", "C:\\two.exe"], "picker", 1000);
    expect(fake.sent.at(-1)).toMatchObject({ type: "attachment.stage", id: "batch", operation_id: "batch", items: [{ source_path: "C:\\one.bin", source: "picker" }, { source_path: "C:\\two.exe", source: "picker" }] });
    acknowledgeStage(fake, "a", "batch", "attachment:server-batch");
    fake.emit("event", { type: "attachment.staged", conversation_id: "a", id: "batch", operation_id: "attachment:server-batch", attachments: [{ ...attachment("a"), attachment_id: "one" }, { ...attachment("a"), attachment_id: "two" }] } satisfies BridgeEvent);
    const refs = await pending; expect(refs.map((ref) => ref.attachment_id)).toEqual(["one", "two"]); expect(JSON.stringify(refs)).not.toMatch(/source_path|file:\/\//u); expect(fake.listenerCount("event")).toBe(0);
  });

  it("stage exige id+operation+conversation exactos en terminales", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentResult(asSidecar(fake), "a", "exact", ["C:\\one.bin"], "drop");
    acknowledgeStage(fake, "a", "exact", "attachment:server-exact");
    fake.emit("event", { type: "attachment.staged", conversation_id: "a", id: "otro", operation_id: "attachment:server-exact", attachments: [attachment("a")] } satisfies BridgeEvent);
    fake.emit("event", { type: "error", conversation_id: "b", id: "exact", operation_id: "attachment:server-exact", message: "cross-talk" } satisfies BridgeEvent);
    expect(fake.listenerCount("event")).toBe(1); expect(fake.listenerCount("state")).toBe(1);
    fake.emit("event", { type: "error", conversation_id: "a", id: "exact", operation_id: "attachment:server-exact", message: "fallo correlacionado" } satisfies BridgeEvent);
    await expect(pending).rejects.toThrow("fallo correlacionado");
    expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("miniatura ignora correlacion cruzada, devuelve bytes acotados sin path y limpia listeners", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentThumbnail(asSidecar(fake), "a", "att", 256, 1000);
    const request = fake.sent.at(-1); expect(request).toMatchObject({ type: "attachment.thumbnail", conversation_id: "a", attachment_id: "att" }); expect(request).not.toHaveProperty("max_edge");
    const id = request?.id; expect(id).toBeTruthy();
    fake.emit("event", { type: "error", id: id!, conversation_id: "b", message: "cross-talk" } satisfies BridgeEvent);
    fake.emit("event", { type: "attachment.thumbnail.result", id: id!, conversation_id: "b", attachment_id: "att", thumbnail: { mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" } } satisfies BridgeEvent);
    fake.emit("event", { type: "attachment.thumbnail.result", id: id!, conversation_id: "a", attachment_id: "att", thumbnail: { mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" } } satisfies BridgeEvent);
    const result = await pending; expect(result).toEqual({ mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" });
    expect(JSON.stringify(result)).not.toMatch(/path|file:\/\//u); expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("miniatura rechaza dimensiones mayores al maximo local sin ampliar el wire", async () => {
    const fake = new FakeSidecar(); const pending = waitForAttachmentThumbnail(asSidecar(fake), "a", "att", 32, 1000);
    const request = fake.sent.at(-1); const id = request?.id; expect(request).not.toHaveProperty("max_edge"); expect(id).toBeTruthy();
    fake.emit("event", { type: "attachment.thumbnail.result", id: id!, conversation_id: "a", attachment_id: "att", thumbnail: { mime_type: "image/png", width: 33, height: 1, data_base64: "AA==" } } satisfies BridgeEvent);
    await expect(pending).rejects.toThrow("maximo solicitado"); expect(fake.listenerCount("event")).toBe(0); expect(fake.listenerCount("state")).toBe(0);
  });

  it("open/reveal mandan solo conversation_id+attachment_id y rechazan IDs malformados", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.openAttachment)?.(trusted, { conversationId: "a", attachmentId: "att" });
    mocks.listeners.get(IPC.revealAttachment)?.(trusted, { conversationId: "a", attachmentId: "att" });
    expect(fake.sent.slice(-2)).toEqual([expect.objectContaining({ type: "attachment.open", conversation_id: "a", attachment_id: "att", id: expect.stringMatching(/^desktop-attachment-/u) }), expect.objectContaining({ type: "attachment.reveal", conversation_id: "a", attachment_id: "att", id: expect.stringMatching(/^desktop-attachment-/u) })]);
    expect(JSON.stringify(fake.sent)).not.toMatch(/path|file:\/\//u);
    mocks.listeners.get(IPC.openAttachment)?.(trusted, { conversationId: "b", attachmentId: "C:\\secret.txt" });
    expect(fake.sent).toHaveLength(2); registration.dispose();
  });

  it("extracción valida los IDs opacos y genera la correlación en main", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.attachmentExtraction)?.(trusted, {
      conversationId: "conversation:1", attachmentId: "attachment:1", id: "renderer-forged", source_path: "C:\\private.txt",
    });
    expect(fake.sent).toEqual([{
      type: "attachment.extraction", id: expect.stringMatching(/^desktop-attachment-/u), conversation_id: "conversation:1", attachment_id: "attachment:1",
    }]);
    expect(fake.sent[0]?.id).not.toBe("renderer-forged");
    expect(trusted.sender.send).not.toHaveBeenCalled();
    registration.dispose();
    expect(mocks.listeners.has(IPC.attachmentExtraction)).toBe(false);
  });

  it("extracción rechaza payloads y IDs inválidos o fuera del límite antes del sidecar", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const invalidIds: unknown[] = [undefined, null, 1, "", "C:\\private.txt", "file:///private.txt", "../attachment", "bad id", "att\u0000", "att\u202E", "a".repeat(MAX_CONVERSATION_ID_LENGTH + 1)];
    const payloads: unknown[] = [null, [], "attachment", ...invalidIds.map((attachmentId) => ({ conversationId: "a", attachmentId })), ...invalidIds.map((conversationId) => ({ conversationId, attachmentId: "att" }))];
    for (const payload of payloads) mocks.listeners.get(IPC.attachmentExtraction)?.(trusted, payload);
    expect(fake.sent).toHaveLength(0);
    expect(trusted.sender.send).toHaveBeenCalledTimes(payloads.length);
    expect(trusted.sender.send).toHaveBeenLastCalledWith(IPC.event, expect.objectContaining({ type: "error" }));
    mocks.listeners.get(IPC.attachmentExtraction)?.(trusted, {
      conversationId: "c".repeat(MAX_CONVERSATION_ID_LENGTH), attachmentId: "a".repeat(MAX_CONVERSATION_ID_LENGTH),
    });
    expect(fake.sent).toHaveLength(1);
    registration.dispose();
  });

  it("extracción ignora otros emisores, subframes y frames ausentes", () => {
    const fake = new FakeSidecar(); const trusted = event(); const other = event();
    const registration = registerIpcMain(asSidecar(fake), { getWebContents: () => trusted.sender as never });
    const listener = mocks.listeners.get(IPC.attachmentExtraction);
    const payload = { conversationId: "a", attachmentId: "att" };
    listener?.(other, payload);
    listener?.({ sender: trusted.sender, senderFrame: {} }, payload);
    listener?.({ sender: trusted.sender, senderFrame: null }, payload);
    expect(fake.sent).toHaveLength(0);
    expect(trusted.sender.send).not.toHaveBeenCalled();
    expect(other.sender.send).not.toHaveBeenCalled();
    listener?.(trusted, payload);
    expect(fake.sent).toHaveLength(1);
    registration.dispose();
  });

  it("corrección de extracción: valida cada campo y genera la correlación en main", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = (payload: unknown) => mocks.listeners.get(IPC.attachmentExtractionUpdate)?.(trusted, payload);
    send({ conversationId: "conversation:1", attachmentId: "attachment:1", preview: "texto corregido", expectedRevision: 2, id: "renderer-forged", source_path: "C:\\private.txt" });
    expect(fake.sent).toEqual([{
      type: "attachment.extraction.update", id: expect.stringMatching(/^desktop-extraction-update-/u), conversation_id: "conversation:1",
      attachment_id: "attachment:1", preview: "texto corregido", expected_revision: 2,
    }]);
    expect(fake.sent[0]?.id).not.toBe("renderer-forged");
    expect(JSON.stringify(fake.sent)).not.toMatch(/private|source_path/u);
    // Un requestId propio y valido se conserva (el renderer correlica con el); uno invalido se rechaza.
    send({ conversationId: "c", attachmentId: "a", preview: "", expectedRevision: 1, requestId: "desktop-extraction-update-mio" });
    expect(fake.sent.at(-1)).toMatchObject({ id: "desktop-extraction-update-mio", preview: "" });
    registration.dispose();
    expect(mocks.listeners.has(IPC.attachmentExtractionUpdate)).toBe(false);
  });

  it("corrección de extracción rechaza payloads inválidos antes del sidecar", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const send = (payload: unknown) => mocks.listeners.get(IPC.attachmentExtractionUpdate)?.(trusted, payload);
    const ok = { conversationId: "c", attachmentId: "a", preview: "x", expectedRevision: 1 };
    const bad: unknown[] = [
      null, [], "texto", { ...ok, conversationId: "" }, { ...ok, attachmentId: "C:\\x.txt" }, { ...ok, attachmentId: "../a" },
      { ...ok, preview: 5 }, { ...ok, preview: undefined }, { ...ok, preview: "x".repeat(MAX_EXTRACTION_CORRECTION_CHARS + 1) }, { ...ok, preview: "a\u0000b" },
      { ...ok, expectedRevision: 0 }, { ...ok, expectedRevision: -1 }, { ...ok, expectedRevision: 1.5 }, { ...ok, expectedRevision: "1" },
      { ...ok, expectedRevision: undefined }, { ...ok, expectedRevision: 2 ** 31 }, { ...ok, expectedRevision: Number.NaN }, { ...ok, requestId: "no es un id" },
    ];
    for (const payload of bad) send(payload);
    expect(fake.sent).toHaveLength(0);
    expect(trusted.sender.send).toHaveBeenCalledTimes(bad.length);
    send({ ...ok, preview: "x".repeat(MAX_EXTRACTION_CORRECTION_CHARS) });
    send({ ...ok, expectedRevision: 2 ** 31 - 1 });
    expect(fake.sent).toHaveLength(2);
    registration.dispose();
  });

  it("corrección de extracción ignora otros emisores y subframes", () => {
    const fake = new FakeSidecar(); const trusted = event(); const other = event();
    const registration = registerIpcMain(asSidecar(fake), { getWebContents: () => trusted.sender as never });
    const listener = mocks.listeners.get(IPC.attachmentExtractionUpdate);
    const payload = { conversationId: "a", attachmentId: "att", preview: "x", expectedRevision: 1 };
    listener?.(other, payload);
    listener?.({ sender: trusted.sender, senderFrame: {} }, payload);
    expect(fake.sent).toHaveLength(0);
    listener?.(trusted, payload);
    expect(fake.sent).toHaveLength(1);
    registration.dispose();
  });

  it("working directory/project usa identidad de aprobacion F2 y nunca approved boolean", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.addWorkingDirectory)?.(trusted, { conversationId: "c", path: "C:\\repo", approved: true });
    expect(fake.sent.at(-1)).toEqual({ type: "working_directory.add", id: expect.stringMatching(/^desktop-path-/u), conversation_id: "c", path: "C:\\repo" });
    mocks.listeners.get(IPC.openAsProject)?.(trusted, { conversationId: "c", path: "C:\\repo", approvalId: "approval-1", confirmationToken: "abrir proyecto", turnId: "tool-turn" });
    expect(fake.sent.at(-1)).toEqual({ type: "project.open", id: expect.stringMatching(/^desktop-path-/u), conversation_id: "c", path: "C:\\repo", approval_id: "approval-1", confirmation_token: "abrir proyecto", turn_id: "tool-turn" });
    mocks.listeners.get(IPC.openAsProject)?.(trusted, { conversationId: "c", path: "C:\\repo", confirmationToken: "sin identidad" });
    mocks.listeners.get(IPC.openAsProject)?.(trusted, { conversationId: "c", path: "C:\\repo", approvalId: "approval-solo" });
    mocks.listeners.get(IPC.openAsProject)?.(trusted, { conversationId: "c", path: "C:\\repo", approvalId: "approval-token", confirmationToken: "sin turn" });
    expect(fake.sent).toHaveLength(2);
    expect(trusted.sender.send).toHaveBeenCalledWith(IPC.event, expect.objectContaining({ type: "error", message: expect.stringContaining("server-owned") }));
    registration.dispose();
  });

  it("tool.run genera id y exige approval_id+turn_id atomicos", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.runTool)?.(trusted, { conversationId: "c", name: "read_file", args: { path: "src/a.ts" } });
    expect(fake.sent.at(-1)).toEqual({ type: "tool.run", id: expect.stringMatching(/^desktop-tool-/u), conversation_id: "c", name: "read_file", args: { path: "src/a.ts" } });
    mocks.listeners.get(IPC.runTool)?.(trusted, { conversationId: "c", name: "read_file", args: {}, approvalId: "approval-only" });
    mocks.listeners.get(IPC.runTool)?.(trusted, { conversationId: "c", name: "read_file", args: {}, confirmationToken: "token", turnId: "turn" });
    expect(fake.sent).toHaveLength(1);
    registration.dispose();
  });

  it("delete exige la frase exacta y, con la conversacion quieta, el updated_at vigente; la abierta y la que trabaja pasan al motor", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    const base = { conversation_id: "a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask" as const, reasoning_effort: "medium" as const, model_target_id: "auto", runtime_status: "idle" as const, queued_position: null, created_at: "old", updated_at: "v1", archived_at: null };
    const remove = (confirmation: string, expectedUpdatedAt: string) => mocks.listeners.get(IPC.deleteConversation)?.(trusted, { conversationId: "a", confirmation, expectedUpdatedAt });
    fake.emit("event", { type: "conversation.catalog", conversations: [base], active_conversation_id: "a" } satisfies BridgeEvent);
    // Quieta: frase distinta o token viejo no llegan al motor.
    remove("a", "v1");
    remove("borrar b", "v1");
    remove("borrar a", "v0");
    expect(fake.sent).toHaveLength(0);
    // La abierta (activa) y quieta, con la frase y el token vigentes, si llega: el motor mueve la activa.
    remove("borrar a", "v1");
    expect(fake.sent.at(-1)).toEqual({ type: "conversation.delete", conversation_id: "a", confirmation: "borrar a", expected_updated_at: "v1" });
    // Con trabajo en curso updated_at se mueve solo: el token del cliente no se compara, la frase sigue siendo exacta.
    for (const status of ["running", "queued", "awaiting_approval"] as const) {
      const before = fake.sent.length;
      fake.emit("event", { type: "conversation.changed", conversation_id: "a", conversation: { ...base, runtime_status: status, updated_at: `moved-${status}` }, change: "runtime" } satisfies BridgeEvent);
      remove("borrar b", "viejo");
      expect(fake.sent).toHaveLength(before);
      remove("borrar a", "viejo");
      expect(fake.sent.at(-1)).toEqual({ type: "conversation.delete", conversation_id: "a", confirmation: "borrar a", expected_updated_at: "viejo" });
      expect(fake.sent).toHaveLength(before + 1);
    }
    // Vuelve a quedar quieta con otro updated_at: el token viejo ya no vale.
    fake.emit("event", { type: "conversation.changed", conversation_id: "a", conversation: { ...base, runtime_status: "idle", updated_at: "v3" }, change: "runtime" } satisfies BridgeEvent);
    const sent = fake.sent.length;
    remove("borrar a", "viejo");
    expect(fake.sent).toHaveLength(sent);
    remove("borrar a", "v3");
    expect(fake.sent).toHaveLength(sent + 1);
    registration.dispose();
  });

  it("approve/reject validan correlacion server-owned A/B, stale y job vacio", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    fake.emit("event", { type: "approval", conversation_id: "a", turn_id: "ta", kind: "patch", confirm_strict: false, summary: "A" } satisfies BridgeEvent);
    mocks.listeners.get(IPC.approve)?.(trusted, { conversationId: "a", turnId: "ta", token: "si" });
    expect(fake.sent.at(-1)).toEqual({ type: "approve", conversation_id: "a", turn_id: "ta", job_id: "", token: "si" });
    const sentAfterApprove = fake.sent.length;
    mocks.listeners.get(IPC.approve)?.(trusted, { conversationId: "a", turnId: "ta", jobId: "", approvalId: "legacy" });
    expect(fake.sent).toHaveLength(sentAfterApprove);
    fake.emit("event", { type: "turn.end", conversation_id: "a", turn_id: "decision-a", status: "error" } satisfies BridgeEvent);
    mocks.listeners.get(IPC.reject)?.(trusted, { conversationId: "a", turnId: "ta", jobId: "", token: "malicioso", approvalId: "legacy" });
    expect(fake.sent.at(-1)).toEqual({ type: "reject", conversation_id: "a", turn_id: "ta", job_id: "" });

    fake.emit("event", { type: "approval", conversation_id: "a", turn_id: "ta2", kind: "action", confirm_strict: false, summary: "A2", job_id: "job-a" } satisfies BridgeEvent);
    fake.emit("event", { type: "approval", conversation_id: "b", turn_id: "tb", kind: "action", confirm_strict: false, summary: "B", job_id: "job-b" } satisfies BridgeEvent);
    const beforeForged = fake.sent.length;
    mocks.listeners.get(IPC.approve)?.(trusted, { conversationId: "a", turnId: "ta", jobId: "job-a" });
    mocks.listeners.get(IPC.approve)?.(trusted, { conversationId: "a", turnId: "ta2", jobId: "job-b" });
    mocks.listeners.get(IPC.reject)?.(trusted, { conversationId: "b", turnId: "ta2", jobId: "job-b" });
    expect(fake.sent).toHaveLength(beforeForged);
    mocks.listeners.get(IPC.reject)?.(trusted, { conversationId: "b", turnId: "tb", jobId: "job-b" });
    expect(fake.sent.at(-1)).toEqual({ type: "reject", conversation_id: "b", turn_id: "tb", job_id: "job-b" });
    registration.dispose();
  });

  it("parallelism.set usa shape 0.5 exacto y bloquea fuera de 1..8", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.setParallelism)?.(trusted, { limit: 8 });
    expect(fake.sent.at(-1)).toEqual({ type: "parallelism.set", parallelism: 8 });
    const count = fake.sent.length;
    mocks.listeners.get(IPC.setParallelism)?.(trusted, { limit: 9 });
    mocks.listeners.get(IPC.setParallelism)?.(trusted, { limit: "2" });
    expect(fake.sent).toHaveLength(count);
    registration.dispose();
  });

  it("model.set admite namespace seguro y bloquea URI, roots, drives y secretos", () => {
    const fake = new FakeSidecar(); const registration = registerIpcMain(asSidecar(fake)); const trusted = event();
    mocks.listeners.get(IPC.setModel)?.(trusted, { conversationId: "c", modelId: "anthropic:claude/sonnet-5+tools" });
    expect(fake.sent.at(-1)).toEqual({ type: "model.set", conversation_id: "c", model_id: "anthropic:claude/sonnet-5+tools" });
    const accepted = fake.sent.length;
    for (const modelId of ["https://example.com/model", "https:example/model", "file:C:/private/model", "provider:C:/model", "provider:/model", "provider/C:secret", "provider/root/model", "provider/home/model", "provider\\model", "provider model", "provider/../model", "provider/token/model", "provider\u202Emodel", "/root/model"]) {
      mocks.listeners.get(IPC.setModel)?.(trusted, { conversationId: "c", modelId });
    }
    expect(fake.sent).toHaveLength(accepted);
    expect(trusted.sender.send).toHaveBeenCalledWith(IPC.event, expect.objectContaining({ type: "error", message: "modelId invalido." }));
    registration.dispose();
  });

  it("acepta archivos regulares .exe/.bin sin ejecutarlos ni abrirlos", async () => {
    const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), "nexo-ipc-test-"));
    try {
      const exe = path.join(directory, "sample.exe"); const bin = path.join(directory, "sample.bin");
      await fs.promises.writeFile(exe, Buffer.from([0])); await fs.promises.writeFile(bin, Buffer.from([1]));
      await expect(validateStagePaths([exe, bin])).resolves.toEqual([path.resolve(exe), path.resolve(bin)]);
    } finally { await fs.promises.rm(directory, { recursive: true, force: true }); }
  });
});

describe("readClipboardPng", () => {
  const item = (types: string[], bytes: Uint8Array) => ({
    types,
    getType: async (type: string) => {
      if (!types.includes(type)) throw new Error(`tipo ausente: ${type}`);
      return new NodeBlob([bytes], { type });
    },
  });

  it("devuelve los bytes PNG del primer elemento con image/png", async () => {
    const png = await readClipboardPng({
      read: async () => [item(["text/plain"], new Uint8Array([1])), item(["image/png"], new Uint8Array([137, 80, 78, 71]))],
    });
    expect([...png]).toEqual([137, 80, 78, 71]);
  });

  it("rechaza un portapapeles sin imagen", async () => {
    await expect(readClipboardPng({ read: async () => [item(["text/plain"], new Uint8Array([1]))] }))
      .rejects.toThrow("El portapapeles no contiene una imagen.");
    await expect(readClipboardPng({ read: async () => [] })).rejects.toThrow("El portapapeles no contiene una imagen.");
  });

  it("rechaza una imagen vacia", async () => {
    await expect(readClipboardPng({ read: async () => [item(["image/png"], new Uint8Array())] }))
      .rejects.toThrow("Imagen de portapapeles vacia.");
  });
});
