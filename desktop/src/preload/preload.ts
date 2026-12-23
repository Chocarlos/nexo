import { contextBridge, ipcRenderer, webUtils, type IpcRendererEvent } from "electron";

import type { NexoBridgeApi, SidecarState } from "../renderer/bridge";
import type { AttachmentRef, BridgeEvent, ConversationId, LogEvent } from "../shared/protocol";
import { IPC } from "../main/ipc";

interface SidecarSnapshot {
  state: SidecarState;
  stateReason: string | null;
  ready: BridgeEvent | null;
  logs: LogEvent[];
  workspace: string | null;
}

const sendConversation = (channel: string, conversationId: ConversationId, payload: object = {}): void => {
  ipcRenderer.send(channel, { conversationId, ...payload });
};

const api: NexoBridgeApi = {
  sendChat: (conversationId, text, attachmentIds = [], missionMode) =>
    sendConversation(IPC.sendChat, conversationId, { text, attachmentIds, ...(missionMode ? { missionMode } : {}) }),
  approve: (conversationId, turnId, jobId, token) =>
    sendConversation(IPC.approve, conversationId, { turnId, jobId, token }),
  reject: (conversationId, turnId, jobId) => sendConversation(IPC.reject, conversationId, { turnId, jobId }),
  cancel: (conversationId, turnId) => sendConversation(IPC.cancel, conversationId, { turnId }),
  requestStatus: (conversationId) => ipcRenderer.send(IPC.requestStatus, { conversationId }),
  listConversations: (includeArchived = true) => ipcRenderer.send(IPC.listConversations, { includeArchived }),
  createConversation: (title) => ipcRenderer.send(IPC.createConversation, { title }),
  activateConversation: (conversationId) => sendConversation(IPC.activateConversation, conversationId),
  requestConversation: (conversationId) => sendConversation(IPC.requestConversation, conversationId),
  requestHistory: (conversationId, before, limit = 50, requestId) => {
    const id = requestId ?? `desktop-history-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.history, conversationId, { before, limit, requestId: id });
    return id;
  },
  renameConversation: (conversationId, title) => sendConversation(IPC.renameConversation, conversationId, { title }),
  archiveConversation: (conversationId) => sendConversation(IPC.archiveConversation, conversationId),
  restoreConversation: (conversationId) => sendConversation(IPC.restoreConversation, conversationId),
  deleteConversation: (conversationId, confirmation, expectedUpdatedAt) =>
    sendConversation(IPC.deleteConversation, conversationId, { confirmation, expectedUpdatedAt }),
  listModels: (conversationId) => ipcRenderer.send(IPC.listModels, { conversationId }),
  setModel: (conversationId, modelId) => sendConversation(IPC.setModel, conversationId, { modelId }),
  setEffort: (conversationId, effort) => sendConversation(IPC.setEffort, conversationId, { effort }),
  listCommands: (conversationId) => sendConversation(IPC.listCommands, conversationId),
  listCredentials: (conversationId) => sendConversation(IPC.listCredentials, conversationId),
  setCredential: (conversationId, credentialName, secret) =>
    sendConversation(IPC.setCredential, conversationId, { credentialName, secret }),
  deleteCredential: (conversationId, credentialName) =>
    sendConversation(IPC.deleteCredential, conversationId, { credentialName }),
  setParallelism: (limit) => ipcRenderer.send(IPC.setParallelism, { limit }),
  removeAttachment: (conversationId, attachmentId) =>
    sendConversation(IPC.removeAttachment, conversationId, { attachmentId }),
  cancelAttachment: (conversationId, operationId) =>
    sendConversation(IPC.cancelAttachment, conversationId, { operationId }),
  getAttachmentThumbnail: (conversationId, attachmentId, maxEdge = 512) =>
    ipcRenderer.invoke(IPC.attachmentThumbnail, { conversationId, attachmentId, maxEdge }),
  openAttachment: (conversationId, attachmentId) =>
    sendConversation(IPC.openAttachment, conversationId, { attachmentId }),
  revealAttachment: (conversationId, attachmentId) =>
    sendConversation(IPC.revealAttachment, conversationId, { attachmentId }),
  requestAttachmentExtraction: (conversationId, attachmentId) =>
    sendConversation(IPC.attachmentExtraction, conversationId, { attachmentId }),
  requestAttachmentExtractionUpdate: (conversationId, attachmentId, preview, expectedRevision, requestId) => {
    const id = requestId ?? `desktop-extraction-update-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.attachmentExtractionUpdate, conversationId, { attachmentId, preview, expectedRevision, requestId: id });
    return id;
  },
  setPermission: (conversationId, mode, warningAccepted, apply) =>
    sendConversation(IPC.setPermission, conversationId, { mode, warningAccepted, apply }),
  addWorkingDirectory: (conversationId, path, approvalId, confirmationToken, turnId) =>
    sendConversation(IPC.addWorkingDirectory, conversationId, { path, approvalId, confirmationToken, turnId }),
  openAsProject: (conversationId, path, approvalId, confirmationToken, turnId) =>
    sendConversation(IPC.openAsProject, conversationId, { path, approvalId, confirmationToken, turnId }),
  runTool: (conversationId, name, args = {}, approvalId, confirmationToken, turnId, requestId) => {
    const id = requestId ?? `desktop-tool-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.runTool, conversationId, { name, args, approvalId, confirmationToken, turnId, requestId: id });
    return id;
  },
  cancelSearch: (conversationId, searchId) =>
    sendConversation(IPC.cancelSearch, conversationId, { searchId }),
  requestGraph: (conversationId, kind, args = {}, requestId) => {
    const id = requestId ?? `desktop-graph-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.graph, conversationId, { kind, args, requestId: id });
    return id;
  },
  requestResponseMode: (conversationId, kind, args = {}, requestId) => {
    const id = requestId ?? `desktop-response-mode-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.responseMode, conversationId, { kind, args, requestId: id });
    return id;
  },
  requestView: (conversationId, kind, requestId, args = {}) => {
    const id = requestId ?? `desktop-view-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.view, conversationId, { kind, args, requestId: id });
    return id;
  },
  requestMission: (conversationId, requestId) => {
    const id = requestId ?? `desktop-mission-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.mission, conversationId, { kind: "mission.get", args: {}, requestId: id });
    return id;
  },
  requestReview: (conversationId, kind, args = {}, requestId) => {
    const id = requestId ?? `desktop-review-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.review, conversationId, { kind, args, requestId: id });
    return id;
  },
  requestCloudPolicy: (conversationId, kind, args = {}, requestId) => {
    const id = requestId ?? `desktop-cloud-policy-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.cloudPolicy, conversationId, { kind, args, requestId: id });
    return id;
  },
  requestIsolation: (conversationId, kind, args = {}, requestId) => {
    const id = requestId ?? `desktop-isolation-${globalThis.crypto.randomUUID()}`;
    sendConversation(IPC.isolation, conversationId, { kind, args, requestId: id });
    return id;
  },
  onEvent(handler): () => void {
    let active = true;
    const deliveredLogs = new Set<string>();
    const deliver = (event: BridgeEvent): void => {
      if (!active) return;
      if (event.type === "log") deliveredLogs.add(logKey(event));
      handler(event);
    };
    const listener = (_event: IpcRendererEvent, event: BridgeEvent): void => deliver(event);
    ipcRenderer.on(IPC.event, listener);
    void currentSnapshot()
      .then((snapshot) => {
        if (!active) return;
        if (snapshot.ready) deliver(snapshot.ready);
        for (const log of snapshot.logs) {
          if (!deliveredLogs.has(logKey(log))) deliver(log);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
      ipcRenderer.removeListener(IPC.event, listener);
    };
  },
  onSidecarState(handler): () => void {
    let active = true;
    const listener = (_event: IpcRendererEvent, payload: unknown): void => {
      if (!active) return;
      const status = normalizeSidecarStatus(payload);
      handler(status.state, status.reason);
    };
    ipcRenderer.on(IPC.sidecarState, listener);
    void currentSnapshot()
      .then((snapshot) => {
        if (active) handler(snapshot.state, snapshot.stateReason);
      })
      .catch(() => undefined);
    return () => {
      active = false;
      ipcRenderer.removeListener(IPC.sidecarState, listener);
    };
  },
  stagePickedFiles: (conversationId) => ipcRenderer.invoke(IPC.stagePickedFiles, { conversationId }),
  pickLibraryPackage: (conversationId, kind, requestId) => ipcRenderer.invoke(IPC.pickLibraryPackage, { conversationId, kind, requestId }),
  pickReleaseDownload: (conversationId, requestId) => ipcRenderer.invoke(IPC.pickReleaseDownload, { conversationId, requestId }),
  stageDroppedFiles: (conversationId, files) => {
    const paths = files.map((file) => webUtils.getPathForFile(file)).filter((value) => value.length > 0);
    return ipcRenderer.invoke(IPC.stageDroppedFiles, { conversationId, paths }) as Promise<AttachmentRef[]>;
  },
  stageClipboardImage: (conversationId) => ipcRenderer.invoke(IPC.stageClipboardImage, { conversationId }),
  pickWorkspace: () => ipcRenderer.invoke(IPC.pickWorkspace),
  getWorkspace: () => ipcRenderer.invoke(IPC.getWorkspace),
  pickDirectory: () => ipcRenderer.invoke(IPC.pickDirectory),
  setChromeTheme: (theme) => ipcRenderer.send(IPC.setChromeTheme, { theme }),
  platform: process.platform === "win32" || process.platform === "darwin" || process.platform === "linux" ? process.platform : "other",
};

contextBridge.exposeInMainWorld("nexo", api);

function currentSnapshot(): Promise<SidecarSnapshot> {
  return ipcRenderer.invoke(IPC.currentState) as Promise<SidecarSnapshot>;
}

function normalizeSidecarStatus(payload: unknown): { state: SidecarState; reason: string | null } {
  const record = isRecord(payload) ? payload : {};
  const raw = record.state ?? payload;
  const state: SidecarState =
    raw === "starting" || raw === "ready" || raw === "reconnecting" || raw === "down" ? raw : "down";
  return { state, reason: typeof record.reason === "string" ? record.reason : null };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function logKey(event: LogEvent): string {
  return `${event.level}\u0000${event.message}`;
}
