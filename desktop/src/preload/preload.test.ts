import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { NexoBridgeApi } from "../renderer/bridge";
import { IPC } from "../main/ipc";

const mocks = vi.hoisted(() => ({ api: undefined as NexoBridgeApi | undefined, send: vi.fn(), invoke: vi.fn(async () => [] as unknown) }));
vi.mock("electron", () => ({
  contextBridge: { exposeInMainWorld: (_name: string, api: NexoBridgeApi) => { mocks.api = api; } },
  ipcRenderer: { send: mocks.send, invoke: mocks.invoke, on: vi.fn(), removeListener: vi.fn() },
  webUtils: { getPathForFile: (file: File) => `C:\\internal\\${file.name}` },
  BrowserWindow: { getFocusedWindow: () => null }, app: { getPath: () => "C:\\temp" }, clipboard: {}, dialog: {},
  ipcMain: { on: vi.fn(), handle: vi.fn(), removeListener: vi.fn(), removeHandler: vi.fn() },
}));

describe("preload seguro de adjuntos", () => {
  const source = fs.readFileSync(path.join(process.cwd(), "src", "preload", "preload.ts"), "utf8").replace(/\r\n/g, "\n");
  beforeAll(async () => { await import("./preload"); });

  it("envia consultas de grafo por el canal tipado con identidad conservada", () => {
    const id = mocks.api!.requestGraph!("a", "graph.impact", { paths: ["app.py"] }, "graph-request");
    expect(id).toBe("graph-request");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.graph, { conversationId: "a", kind: "graph.impact", args: { paths: ["app.py"] }, requestId: id });
  });
  it("envia las vistas de memoria y observabilidad por su canal", () => {
    expect(mocks.api!.requestView!("a", "observability.get", "view-own")).toBe("view-own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.view, { conversationId: "a", kind: "observability.get", args: {}, requestId: "view-own" });
  });
  it("envia mission.get por su canal con el id del caller", () => {
    const id = mocks.api!.requestMission!("a", "mission-own");
    expect(id).toBe("mission-own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.mission, { conversationId: "a", kind: "mission.get", args: {}, requestId: id });
  });
  it("envia review.get por su canal sin argumentos y con el id del caller", () => {
    const id = mocks.api!.requestReview!("a", "review.get", {}, "review-own");
    expect(id).toBe("review-own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.review, { conversationId: "a", kind: "review.get", args: {}, requestId: id });
  });
  it("envia mode.set por el canal de enfoque con el id del caller", () => {
    const id = mocks.api!.requestResponseMode!("a", "mode.set", { control: "pinned", mode: "revision" }, "focus-own");
    expect(id).toBe("focus-own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.responseMode, { conversationId: "a", kind: "mode.set", args: { control: "pinned", mode: "revision" }, requestId: id });
  });
  it("envia politica cloud con la identidad del caller y proyecto esperado", () => {
    const args = { enabled: true, consent_version: "v1", project_id: "a".repeat(24) };
    expect(mocks.api!.requestCloudPolicy!("a", "cloud.policy.set", args, "own")).toBe("own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.cloudPolicy, { conversationId: "a", kind: "cloud.policy.set", args, requestId: "own" });
  });

  it("envia aislamiento por su canal con la identidad del caller", () => {
    const args = { mode: "auto" };
    expect(mocks.api!.requestIsolation!("a", "isolation.set", args, "own")).toBe("own");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.isolation, { conversationId: "a", kind: "isolation.set", args, requestId: "own" });
    expect(mocks.api!.requestIsolation!("a", "isolation.get")).toMatch(/^desktop-isolation-/);
  });

  it("devuelve el mismo id de tool.run que envia a main", () => {
    const id = mocks.api!.runTool("a", "graph.get", {});
    expect(id).toMatch(/^desktop-tool-/);
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.runTool, expect.objectContaining({ conversationId: "a", requestId: id }));
    expect(mocks.api!.runTool("a", "read_file", {}, undefined, undefined, undefined, "explicit-id")).toBe("explicit-id");
    expect(mocks.send).toHaveBeenLastCalledWith(IPC.runTool, expect.objectContaining({ requestId: "explicit-id" }));
  });

  it("expone el tema del marco solo por nombre y la plataforma", () => {
    mocks.api!.setChromeTheme?.("dark");
    expect(mocks.send).toHaveBeenCalledWith(IPC.setChromeTheme, { theme: "dark" });
    expect(["win32", "darwin", "linux", "other"]).toContain(mocks.api!.platform);
  });

  it("usa webUtils y no usa File.path, file URLs ni shell", () => {
    expect(source).toContain("webUtils.getPathForFile"); expect(source).not.toMatch(/file\s*\.\s*path/u);
    expect(source).not.toContain("file://"); expect(source).not.toContain("shell.openPath");
  });

  it("drop convierte File solo dentro de preload y devuelve DTO sin path", async () => {
    const result = [{ attachment_id: "att", conversation_id: "a", display_name: "x.bin", mime_type: "application/octet-stream", size_bytes: 1, sha256: "a", source: "drop", extraction_status: "ready", created_at: "now" }];
    mocks.invoke.mockResolvedValueOnce(result);
    await expect(mocks.api!.stageDroppedFiles("a", [{ name: "x.bin" } as unknown as File])).resolves.toEqual(result);
    expect(mocks.invoke).toHaveBeenCalledWith(IPC.stageDroppedFiles, { conversationId: "a", paths: ["C:\\internal\\x.bin"] });
    expect(JSON.stringify(result)).not.toMatch(/path|file:\/\//u);
  });

  it("open/reveal solo envian conversationId+attachmentId", () => {
    mocks.api!.openAttachment("a", "att"); mocks.api!.revealAttachment("a", "att");
    expect(mocks.send).toHaveBeenCalledWith(IPC.openAttachment, { conversationId: "a", attachmentId: "att" });
    expect(mocks.send).toHaveBeenCalledWith(IPC.revealAttachment, { conversationId: "a", attachmentId: "att" });
  });

  it("extracción envía solo los IDs opacos por su canal dedicado", () => {
    mocks.send.mockClear(); mocks.invoke.mockClear();
    mocks.api!.requestAttachmentExtraction("conversation:1", "attachment:1");
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith(IPC.attachmentExtraction, { conversationId: "conversation:1", attachmentId: "attachment:1" });
    expect(mocks.invoke).not.toHaveBeenCalled();
  });

  it("corrección de extracción envía solo ids opacos, texto y revisión, y devuelve el id de correlación", () => {
    mocks.send.mockClear();
    const id = mocks.api!.requestAttachmentExtractionUpdate!("conversation:1", "attachment:1", "texto nuevo", 3);
    expect(id).toMatch(/^desktop-extraction-update-/u);
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith(IPC.attachmentExtractionUpdate, { conversationId: "conversation:1", attachmentId: "attachment:1", preview: "texto nuevo", expectedRevision: 3, requestId: id });
    mocks.send.mockClear();
    expect(mocks.api!.requestAttachmentExtractionUpdate!("c", "a", "", 1, "desktop-extraction-update-propio")).toBe("desktop-extraction-update-propio");
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith(IPC.attachmentExtractionUpdate, { conversationId: "c", attachmentId: "a", preview: "", expectedRevision: 1, requestId: "desktop-extraction-update-propio" });
  });

  it("path requests exponen solo identidad server-owned, nunca approved", () => {
    mocks.api!.addWorkingDirectory("c", "C:\\repo");
    mocks.api!.openAsProject("c", "C:\\repo", "approval-1", "confirmar", "tool-turn");
    expect(mocks.send).toHaveBeenCalledWith(IPC.addWorkingDirectory, { conversationId: "c", path: "C:\\repo", approvalId: undefined, confirmationToken: undefined, turnId: undefined });
    expect(mocks.send).toHaveBeenCalledWith(IPC.openAsProject, { conversationId: "c", path: "C:\\repo", approvalId: "approval-1", confirmationToken: "confirmar", turnId: "tool-turn" });
    expect(mocks.send.mock.calls.flatMap((call) => Object.keys(call[1] as object))).not.toContain("approved");
  });

  it("cerca snapshots asincronos despues de unsubscribe", () => {
    expect(source).toContain("let active = true"); expect(source).toContain("active = false"); expect(source).toContain(".catch(() => undefined)");
  });
});
