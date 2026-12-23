import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import {
  BrowserWindow,
  app,
  clipboard,
  dialog,
  ipcMain,
  type IpcMainEvent,
  type IpcMainInvokeEvent,
  type WebContents,
} from "electron";

import {
  MAX_ATTACHMENT_IDS,
  MAX_EXTRACTION_CORRECTION_CHARS,
  MAX_CONVERSATION_ID_LENGTH,
  MAX_PARALLELISM,
  SANDBOX_MODES,
  SANDBOX_PROVIDERS,
  SANDBOX_SESSIONS,
  isReasoningEffort,
  type AttachmentRef,
  type AttachmentThumbnailEvent,
  type BridgeEvent,
  type BridgeRequest,
  isMissionMode,
  isTurnMode,
  isTurnModeControl,
  type MissionMode,
  type ConversationId,
  type LogEvent,
  type PermissionMode,
} from "../shared/protocol";
import type { Sidecar, SidecarState, SidecarStatus } from "./sidecar";
import { normalizeAttachmentRef } from "./ndjson";
import { releaseChannelRequest, releaseDestinationRequest } from "./releaseChannel";
import { parseChromeThemePayload, type ChromeTheme } from "./windowChrome";

export const IPC = {
  event: "nexo:event",
  sidecarState: "nexo:sidecar-state",
  sendChat: "nexo:send-chat",
  approve: "nexo:approve",
  reject: "nexo:reject",
  cancel: "nexo:cancel",
  requestStatus: "nexo:request-status",
  listConversations: "nexo:conversation-list",
  createConversation: "nexo:conversation-create",
  activateConversation: "nexo:conversation-activate",
  requestConversation: "nexo:conversation-get",
  history: "nexo:conversation-history",
  renameConversation: "nexo:conversation-rename",
  archiveConversation: "nexo:conversation-archive",
  restoreConversation: "nexo:conversation-restore",
  deleteConversation: "nexo:conversation-delete",
  listModels: "nexo:model-list",
  setModel: "nexo:model-set",
  setEffort: "nexo:effort-set",
  listCommands: "nexo:commands-list",
  listCredentials: "nexo:credentials-list",
  setCredential: "nexo:credentials-set",
  deleteCredential: "nexo:credentials-delete",
  setParallelism: "nexo:parallelism-set",
  removeAttachment: "nexo:attachment-remove",
  cancelAttachment: "nexo:attachment-cancel",
  attachmentThumbnail: "nexo:attachment-thumbnail",
  openAttachment: "nexo:attachment-open",
  revealAttachment: "nexo:attachment-reveal",
  attachmentExtraction: "nexo:attachment-extraction",
  attachmentExtractionUpdate: "nexo:attachment-extraction-update",
  setPermission: "nexo:set-permission",
  addWorkingDirectory: "nexo:add-working-directory",
  openAsProject: "nexo:open-as-project",
  runTool: "nexo:run-tool",
  graph: "nexo:graph",
  responseMode: "nexo:response-mode",
  cloudPolicy: "nexo:cloud-policy",
  isolation: "nexo:isolation",
  review: "nexo:review",
  mission: "nexo:mission",
  view: "nexo:view",
  cancelSearch: "nexo:cancel-search",
  stagePickedFiles: "nexo:attachment-pick",
  pickLibraryPackage: "nexo:library-pick",
  pickReleaseDownload: "nexo:release-download-pick",
  stageDroppedFiles: "nexo:attachment-drop",
  stageClipboardImage: "nexo:attachment-clipboard",
  pickWorkspace: "nexo:pick-workspace",
  pickDirectory: "nexo:pick-directory",
  getWorkspace: "nexo:get-workspace",
  currentState: "nexo:current-state",
  setChromeTheme: "nexo:set-chrome-theme",
} as const;

export interface SidecarSnapshot {
  state: SidecarState;
  stateReason: string | null;
  ready: BridgeEvent | null;
  logs: LogEvent[];
  workspace: string | null;
}

export interface IpcRuntimeOptions {
  getWorkspace?: () => string | null;
  setWorkspace?: (workspace: string) => Promise<void>;
  getWebContents?: () => WebContents | null;
  /** Aplica el tema al marco de la ventana (overlay de controles y fondo). */
  applyChromeTheme?: (theme: ChromeTheme) => void;
}

export interface IpcRegistration {
  dispose(): void;
}

const MAX_TEXT = 1_000_000;
const MAX_TITLE = 200;
const THUMBNAIL_TIMEOUT_MS = 15_000;
const MAX_THUMBNAIL_EDGE = 16_384;
const MAX_THUMBNAIL_BASE64 = 350_000;
interface PendingStageWait {
  requestCancellation(): void;
  abort(): void;
}
const pendingStageWaits = new WeakMap<Sidecar, Map<string, PendingStageWait>>();

export function registerIpcMain(sidecar: Sidecar, options: IpcRuntimeOptions = {}): IpcRegistration {
  const listeners: Array<{ channel: string; listener: (event: IpcMainEvent, payload?: unknown) => void }> = [];
  const handles: string[] = [];
  const runtimeStatus = new Map<ConversationId, string>();
  const updatedAt = new Map<ConversationId, string>();
  const pendingApprovals = new Map<ConversationId, { turnId: string; jobId: string; submitted: boolean }>();
  const trackRuntime = (event: BridgeEvent): void => {
    if (event.type === "runtime.status") runtimeStatus.set(event.conversation_id, event.status);
    if (event.type === "conversation.catalog") {
      const catalogIds = new Set(event.conversations.map((summary) => summary.conversation_id));
      runtimeStatus.clear(); updatedAt.clear();
      for (const id of pendingApprovals.keys()) if (!catalogIds.has(id)) pendingApprovals.delete(id);
      for (const summary of event.conversations) {
        runtimeStatus.set(summary.conversation_id, summary.runtime_status); updatedAt.set(summary.conversation_id, summary.updated_at);
      }
    }
    if (event.type === "conversation.changed") {
      runtimeStatus.set(event.conversation.conversation_id, event.conversation.runtime_status);
      updatedAt.set(event.conversation.conversation_id, event.conversation.updated_at);
    }
    if (event.type === "approval") {
      pendingApprovals.set(event.conversation_id, { turnId: event.turn_id, jobId: event.job_id ?? "", submitted: false });
    }
    if (event.type === "conversation.deleted") {
      pendingApprovals.delete(event.deleted_conversation_id);
      runtimeStatus.delete(event.deleted_conversation_id);
      updatedAt.delete(event.deleted_conversation_id);
    }
    if (event.type === "turn.end") {
      const pending = pendingApprovals.get(event.conversation_id);
      if (pending?.submitted) {
        if (event.status === "ok") pendingApprovals.delete(event.conversation_id);
        else if (event.status === "error" || event.status === "cancelled") pendingApprovals.set(event.conversation_id, { ...pending, submitted: false });
      }
    }
  };
  sidecar.on("event", trackRuntime);
  const trusted = (event: IpcMainEvent | IpcMainInvokeEvent): boolean => {
    const expected = options.getWebContents?.();
    return (
      (expected === undefined || (expected !== null && !expected.isDestroyed() && event.sender === expected)) &&
      event.senderFrame !== null && event.senderFrame === event.sender.mainFrame
    );
  };
  const on = (channel: string, handler: (payload: unknown) => void): void => {
    const listener = (event: IpcMainEvent, payload?: unknown): void => {
      if (!trusted(event)) return;
      try {
        handler(payload);
      } catch (error) {
        const record = payload !== null && typeof payload === "object" && !Array.isArray(payload) ? payload as Record<string, unknown> : {};
        const requestId = typeof record.requestId === "string" && /^[A-Za-z0-9._:-]{1,128}$/u.test(record.requestId) ? record.requestId : undefined;
        event.sender.send(IPC.event, { type: "error", message: validationMessage(error), ...(requestId ? { id: requestId } : {}) } satisfies BridgeEvent);
      }
    };
    ipcMain.on(channel, listener);
    listeners.push({ channel, listener });
  };
  const handle = (channel: string, handler: (event: IpcMainInvokeEvent, payload: unknown) => unknown): void => {
    ipcMain.handle(channel, async (event, payload: unknown) => {
      if (!trusted(event)) throw new Error("Origen IPC no confiable.");
      return handler(event, payload);
    });
    handles.push(channel);
  };

  // Tema del marco: payload invalido se ignora en silencio (no es un error del usuario).
  on(IPC.setChromeTheme, (payload) => {
    const theme = parseChromeThemePayload(payload);
    if (theme !== null) options.applyChromeTheme?.(theme);
  });
    on(IPC.sendChat, (payload) => {
    const record = plainRecord(payload);
    const conversationId = conversationIdFrom(record);
    const text = requiredString(record.text, "text", MAX_TEXT, true);
    const attachmentIds = stringIds(record.attachmentIds, "attachmentIds", MAX_ATTACHMENT_IDS);
    const missionMode = record.missionMode;
    if (missionMode !== undefined && !isMissionMode(missionMode)) throw new Error("MissionMode invalido.");
    if (text.trim().length === 0 && attachmentIds.length === 0) throw new Error("El mensaje esta vacio.");
    sidecar.send({ type: "chat", conversation_id: conversationId, text, attachment_ids: attachmentIds, ...(missionMode !== undefined ? { mission_mode: missionMode as MissionMode } : {}) });
  });
  on(IPC.approve, (payload) => {
    const record = plainRecord(payload);
    const conversationId = conversationIdFrom(record);
    const turnId = requiredId(record.turnId, "turnId");
    const jobId = approvalJobId(record.jobId);
    assertPendingApproval(pendingApprovals, conversationId, turnId, jobId);
    const request: BridgeRequest = { type: "approve", conversation_id: conversationId, turn_id: turnId, job_id: jobId };
    assignOptional(request, "token", optionalString(record.token, 500));
    sidecar.send(request);
    pendingApprovals.set(conversationId, { turnId, jobId, submitted: true });
  });
  on(IPC.reject, (payload) => {
    const record = plainRecord(payload);
    const conversationId = conversationIdFrom(record);
    const turnId = requiredId(record.turnId, "turnId");
    const jobId = approvalJobId(record.jobId);
    assertPendingApproval(pendingApprovals, conversationId, turnId, jobId);
    sidecar.send({ type: "reject", conversation_id: conversationId, turn_id: turnId, job_id: jobId });
    pendingApprovals.set(conversationId, { turnId, jobId, submitted: true });
  });
  on(IPC.cancel, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "cancel", conversation_id: conversationIdFrom(record), turn_id: requiredId(record.turnId, "turnId") });
  });
  on(IPC.requestStatus, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "status", conversation_id: conversationIdFrom(record) });
  });
  on(IPC.listConversations, () => sidecar.send({ type: "conversation.list" }));
  on(IPC.createConversation, (payload) => {
    const record = plainRecord(payload);
    const request: BridgeRequest = { type: "conversation.create" };
    assignOptional(request, "title", optionalString(record.title, MAX_TITLE));
    sidecar.send(request);
  });
  bindConversationOnly(on, IPC.activateConversation, "conversation.activate", sidecar);
  bindConversationOnly(on, IPC.requestConversation, "conversation.get", sidecar);
  on(IPC.history, (payload) => {
    const record = plainRecord(payload);
    if (Object.keys(record).some((key) => !["conversationId", "before", "limit", "requestId"].includes(key))
      || (record.before !== undefined && (typeof record.before !== "string" || !/^[a-f0-9]{32}:[1-9][0-9]{0,15}$/.test(record.before)))
      || (record.limit !== undefined && (!Number.isSafeInteger(record.limit) || Number(record.limit) < 1 || Number(record.limit) > 50))) throw new Error("Pagina de historial invalida.");
    sidecar.send({ type: "conversation.history.get", conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-history-${randomUUID()}`, ...(record.before !== undefined ? { before: record.before as string } : {}), limit: Number(record.limit ?? 50) });
  });
  on(IPC.renameConversation, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "conversation.rename", conversation_id: conversationIdFrom(record), title: requiredString(record.title, "title", MAX_TITLE) });
  });
  bindConversationOnly(on, IPC.archiveConversation, "conversation.archive", sidecar);
  bindConversationOnly(on, IPC.restoreConversation, "conversation.restore", sidecar);
  on(IPC.deleteConversation, (payload) => {
    const record = plainRecord(payload);
    const conversationId = conversationIdFrom(record);
    const confirmation = requiredString(record.confirmation, "confirmation", MAX_CONVERSATION_ID_LENGTH + 7);
    const expectedUpdatedAt = requiredString(record.expectedUpdatedAt, "expectedUpdatedAt", 100);
    if (confirmation !== `borrar ${conversationId}`) throw new Error("La confirmacion de borrado no coincide.");
    // La abierta y la que trabaja tambien se pueden borrar: el motor detiene su trabajo, mueve la activa y relee el
    // updated_at vigente (con trabajo en curso se mueve solo). Por eso el token del cliente solo se compara con la
    // conversacion quieta; la frase exacta se exige siempre.
    const status = runtimeStatus.get(conversationId);
    const working = status === "running" || status === "queued" || status === "awaiting_approval";
    if (!working && updatedAt.has(conversationId) && updatedAt.get(conversationId) !== expectedUpdatedAt) throw new Error("La conversacion cambio; actualiza antes de borrar.");
    sidecar.send({ type: "conversation.delete", conversation_id: conversationId, confirmation, expected_updated_at: expectedUpdatedAt });
  });
  on(IPC.listModels, (payload) => {
    sidecar.send({ type: "model.list", conversation_id: conversationIdFrom(plainRecord(payload)) });
  });
  on(IPC.setModel, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "model.set", conversation_id: conversationIdFrom(record), model_id: requiredModelTargetId(record.modelId) });
  });
  on(IPC.setEffort, (payload) => {
    const record = plainRecord(payload);
    if (!isReasoningEffort(record.effort)) throw new Error("Effort invalido.");
    sidecar.send({ type: "effort.set", conversation_id: conversationIdFrom(record), effort: record.effort });
  });
  on(IPC.listCommands, (payload) => sidecar.send({ type: "commands.list", conversation_id: conversationIdFrom(plainRecord(payload)) }));
  on(IPC.listCredentials, (payload) => sidecar.send({ type: "credentials.list", conversation_id: conversationIdFrom(plainRecord(payload)) }));
  on(IPC.setCredential, (payload) => {
    const record = plainRecord(payload);
    const credentialName = credentialNameFrom(record.credentialName);
    // This is deliberately sent once and never stored by main or renderer.
    const secret = requiredSecret(record.secret);
    sidecar.send({ type: "credentials.set", id: `desktop-credential-${randomUUID()}`, conversation_id: conversationIdFrom(record), credential_name: credentialName, secret });
  });
  on(IPC.deleteCredential, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "credentials.delete", id: `desktop-credential-${randomUUID()}`, conversation_id: conversationIdFrom(record), credential_name: credentialNameFrom(record.credentialName) });
  });
  on(IPC.setParallelism, (payload) => {
    const limit = plainRecord(payload).limit;
    if (!Number.isInteger(limit) || Number(limit) < 1 || Number(limit) > MAX_PARALLELISM) throw new Error("Limite paralelo fuera de 1..8.");
    sidecar.send({ type: "parallelism.set", parallelism: Number(limit) });
  });
  bindAttachmentRemove(on, IPC.removeAttachment, sidecar);
  on(IPC.cancelAttachment, (payload) => {
    const record = plainRecord(payload);
    cancelAttachmentOperation(sidecar, conversationIdFrom(record), requiredId(record.operationId, "operationId"));
  });
  on(IPC.openAttachment, (payload) => sendAttachmentAction(sidecar, "attachment.open", payload));
  on(IPC.revealAttachment, (payload) => sendAttachmentAction(sidecar, "attachment.reveal", payload));
  on(IPC.attachmentExtraction, (payload) => sendAttachmentAction(sidecar, "attachment.extraction", payload));
  on(IPC.attachmentExtractionUpdate, (payload) => {
    const record = plainRecord(payload);
    // preview vacio es valido (borrar una extraccion mala); NUL y excesos los rechaza el bridge, pero se cortan aqui primero.
    const preview = requiredString(record.preview, "preview", MAX_EXTRACTION_CORRECTION_CHARS, true);
    if (preview.includes("\u0000")) throw new Error("preview invalido.");
    sidecar.send({
      type: "attachment.extraction.update",
      id: optionalId(record.requestId) ?? `desktop-extraction-update-${randomUUID()}`,
      conversation_id: conversationIdFrom(record),
      attachment_id: requiredId(record.attachmentId, "attachmentId"),
      preview,
      expected_revision: boundedInteger(record.expectedRevision, "expectedRevision", 1, 2_147_483_647),
    });
  });
  on(IPC.setPermission, (payload) => {
    const record = plainRecord(payload);
    const mode = permissionMode(record.mode);
    const request: BridgeRequest = { type: "permission.set", conversation_id: conversationIdFrom(record), mode };
    if (record.warningAccepted === true) request.warning_accepted = true;
    if (record.apply === "interrupt_now" || record.apply === "next_turn") request.apply = record.apply;
    sidecar.send(request);
  });
  on(IPC.addWorkingDirectory, (payload) => sendPathRequest(sidecar, "working_directory.add", payload));
  on(IPC.openAsProject, (payload) => sendPathRequest(sidecar, "project.open", payload));
  on(IPC.graph, (payload) => {
    const record = plainRecord(payload);
    const kind = requiredString(record.kind, "kind", 40);
    const args = plainRecord(record.args);
    const allowed: Record<string, readonly string[]> = { "graph.get": ["max_nodes"], "graph.rebuild": ["max_nodes"], "graph.impact": ["paths"], "graph.subgraph": ["root", "max_nodes"], "graph.ask": ["question", "selected_id"] };
    if (!Object.hasOwn(allowed, kind) || Object.keys(args).some((key) => !allowed[kind].includes(key))) throw new Error("Peticion de grafo invalida.");
    const fields: Record<string, unknown> = {};
    if (args.max_nodes !== undefined) {
      if (!Number.isInteger(args.max_nodes) || typeof args.max_nodes !== "number" || args.max_nodes < 1 || args.max_nodes > 2000) throw new Error("Limite de grafo invalido.");
      fields.max_nodes = args.max_nodes;
    }
    if (kind === "graph.impact") {
      if (!Array.isArray(args.paths) || args.paths.length < 1 || args.paths.length > 20) throw new Error("Rutas de impacto invalidas.");
      fields.paths = args.paths.map((item) => requiredString(item, "path", 2000));
    }
    if (kind === "graph.subgraph") fields.root = requiredString(args.root, "root", 2000);
    if (kind === "graph.ask") fields.question = requiredString(args.question, "question", 2000);
    if (kind === "graph.ask" && args.selected_id !== undefined) fields.selected_id = requiredString(args.selected_id, "selected_id", 2000);
    sidecar.send({ ...fields, type: kind, id: optionalId(record.requestId) ?? `desktop-graph-${randomUUID()}`, conversation_id: conversationIdFrom(record) } as BridgeRequest);
  });
  on(IPC.responseMode, (payload) => {
    const record = plainRecord(payload);
    const kind = record.kind;
    if (kind !== "mode.get" && kind !== "mode.set") throw new Error("Peticion de enfoque invalida.");
    const args = plainRecord(record.args);
    const allowed = kind === "mode.get" ? [] : ["control", "mode"];
    if (Object.keys(args).some((key) => !allowed.includes(key))) throw new Error("Campos de enfoque invalidos.");
    const fields: Record<string, unknown> = {};
    if (kind === "mode.set") {
      if (!isTurnModeControl(args.control) || (args.mode !== undefined && !isTurnMode(args.mode)) || (args.control === "pinned" && !isTurnMode(args.mode))) throw new Error("Configuracion de enfoque invalida.");
      fields.control = args.control;
      if (args.mode !== undefined) fields.mode = args.mode;
    }
    sidecar.send({ type: kind, conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-response-mode-${randomUUID()}`, ...fields } as BridgeRequest);
  });
  on(IPC.view, (payload) => {
    const record = plainRecord(payload);
    const kind = record.kind;
    const args = plainRecord(record.args);
    const base = { conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-view-${randomUUID()}` };
    if (kind === "approval.list" || kind === "approval.get" || kind === "approval.action") {
      const allowed = kind === "approval.list" ? [] : kind === "approval.get" ? ["approval_id"] : ["approval_id", "operation", "grant_id", "confirmation_token"];
      if (Object.keys(args).some((key) => !allowed.includes(key)) || (kind !== "approval.list" && (typeof args.approval_id !== "string" || !args.approval_id || args.approval_id.length > 200))) throw new Error("Seleccion de aprobacion invalida.");
      if (kind === "approval.list") sidecar.send({ type: kind, ...base });
      else if (kind === "approval.get") sidecar.send({ type: kind, ...base, approval_id: args.approval_id as string });
      else {
        if (args.operation !== "open" && args.operation !== "approve" && args.operation !== "reject") throw new Error("Decision de aprobacion invalida.");
        if ((args.grant_id !== undefined && (typeof args.grant_id !== "string" || args.grant_id.length > 128)) || (args.confirmation_token !== undefined && (typeof args.confirmation_token !== "string" || args.confirmation_token.length > 300))) throw new Error("Grant de aprobacion invalido.");
        sidecar.send({ type: kind, ...base, approval_id: args.approval_id as string, operation: args.operation, ...(args.grant_id !== undefined ? { grant_id: args.grant_id as string } : {}), ...(args.confirmation_token !== undefined ? { confirmation_token: args.confirmation_token as string } : {}) });
      }
    } else if (kind === "proc.list" || kind === "patch.list" || kind === "memory.get" || kind === "observability.get" || kind === "library.get" || kind === "diagnostics.get") {
      if (Object.keys(args).length > 0) throw new Error("Peticion de vista invalida.");
      sidecar.send({ type: kind, ...base });
    } else if (kind === "library.skill.set") {
      if (Object.keys(args).some((key) => key !== "skill_id" && key !== "enabled") || typeof args.skill_id !== "string" || !/^[a-z0-9._-]{1,80}$/.test(args.skill_id) || typeof args.enabled !== "boolean") throw new Error("Activacion de Skill invalida.");
      sidecar.send({ type: kind, ...base, skill_id: args.skill_id, enabled: args.enabled });
    } else if (kind === "mission.list") {
      if (Object.keys(args).some((key) => key !== "offset" && key !== "limit")
        || (args.offset !== undefined && (!Number.isSafeInteger(args.offset) || Number(args.offset) < 0 || Number(args.offset) > 10000))
        || (args.limit !== undefined && (!Number.isSafeInteger(args.limit) || Number(args.limit) < 1 || Number(args.limit) > 50))) throw new Error("Lista de misiones invalida.");
      sidecar.send({ type: kind, ...base, ...(args.offset !== undefined ? { offset: Number(args.offset) } : {}), ...(args.limit !== undefined ? { limit: Number(args.limit) } : {}) });
    } else if (kind === "proc.subscribe" || kind === "proc.unsubscribe") {
      if (Object.keys(args).some((key) => key !== "stream_id") || typeof args.stream_id !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(args.stream_id)) throw new Error("Suscripcion de proceso invalida.");
      sidecar.send({ type: kind, ...base, stream_id: args.stream_id });
    } else if (kind === "mission.subagents.get") {
      if (Object.keys(args).some((key) => key !== "mission_id") || (args.mission_id !== undefined && (typeof args.mission_id !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(args.mission_id)))) throw new Error("Peticion de subagentes invalida.");
      sidecar.send({ type: kind, ...base, ...(args.mission_id !== undefined ? { mission_id: args.mission_id as string } : {}) });
    } else if (kind === "mission.resume" || kind === "mission.cancel" || kind === "mission.report.get") {
      if (Object.keys(args).some((key) => key !== "mission_id") || typeof args.mission_id !== "string" || !/^mission_[0-9a-f]{12}$/.test(args.mission_id)) throw new Error("Informe de mision invalido.");
      sidecar.send({ type: kind, ...base, mission_id: args.mission_id });
    } else if (kind === "library.action.prepare") {
      // Solo retiradas: instalar pasa por el dialogo nativo (pickLibraryPackage) y la ruta nunca sale del renderer.
      if (Object.keys(args).some((key) => key !== "action" && key !== "item_id") || (args.action !== "remove_extra" && args.action !== "remove_skill" && args.action !== "remove_plugin" && args.action !== "enable_plugin" && args.action !== "disable_plugin")
        || typeof args.item_id !== "string" || !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(args.item_id)) throw new Error("Accion de paquete invalida.");
      sidecar.send({ type: kind, ...base, action: args.action, item_id: args.item_id });
    } else if (kind === "library.action.commit") {
      if (Object.keys(args).some((key) => !["approval_id", "confirmation_token", "approved"].includes(key)) || typeof args.approved !== "boolean"
        || typeof args.approval_id !== "string" || args.approval_id.length === 0 || args.approval_id.length > 128
        || typeof args.confirmation_token !== "string" || args.confirmation_token.length > 200) throw new Error("Confirmacion de paquete invalida.");
      sidecar.send({ type: kind, ...base, approval_id: args.approval_id, confirmation_token: args.confirmation_token, approved: args.approved });
    } else if (kind === "diagnostics.action") {
      if (Object.keys(args).some((key) => !["operation", "license", "package_id", "version", "approval_id", "confirmation_token"].includes(key))
        || !["license.import", "license.clear", "update.list", "update.check", "update.apply", "update.rollback"].includes(String(args.operation))) throw new Error("Accion de mantenimiento invalida.");
      for (const key of ["license", "package_id", "version", "approval_id", "confirmation_token"]) {
        if (args[key] !== undefined && (typeof args[key] !== "string" || (args[key] as string).length > (key === "license" ? 65536 : 120))) throw new Error("Argumento de mantenimiento invalido.");
      }
      sidecar.send({ type: kind, ...base, ...args } as BridgeRequest);
    } else if (kind === "memory.action") {
      if (Object.keys(args).some((key) => !["operation", "pattern_id", "approval_id", "confirmation_token"].includes(key)) || !["status", "dream", "forget"].includes(String(args.operation))) throw new Error("Operacion de memoria invalida.");
      for (const key of ["pattern_id", "approval_id", "confirmation_token"]) {
        if (args[key] !== undefined && (typeof args[key] !== "string" || !(args[key] as string).length || (args[key] as string).length > 200 || /[\p{Cc}\p{Cf}]/u.test(args[key] as string))) throw new Error("Campo de memoria invalido.");
      }
      sidecar.send({ type: kind, ...base, ...args } as BridgeRequest);
    } else if (kind === "model.action") {
      if (Object.keys(args).some((key) => !["operation", "alias", "model", "fallback_order", "approval_id", "confirmation_token"].includes(key))
        || !["status", "connection", "download", "benchmark", "fallback"].includes(String(args.operation))) throw new Error("Operacion de modelos invalida.");
      for (const key of ["alias", "model", "approval_id", "confirmation_token"]) {
        if (args[key] !== undefined && (typeof args[key] !== "string" || !(args[key] as string).length || (args[key] as string).length > 200 || /[\p{Cc}\p{Cf}]/u.test(args[key] as string))) throw new Error("Campo de modelos invalido.");
      }
      if (args.fallback_order !== undefined && (!Array.isArray(args.fallback_order) || args.fallback_order.length > 16 || args.fallback_order.some((v) => typeof v !== "string" || v.length > 100))) throw new Error("Orden de respaldo invalido.");
      sidecar.send({ type: kind, ...base, ...args } as BridgeRequest);
    } else if (kind === "release.channel") {
      // Destino y version instalada los fija este proceso; la carpeta, el dialogo nativo (pickReleaseDownload).
      sidecar.send(releaseChannelRequest(args, base, { platform: process.platform, arch: process.arch, version: app.getVersion() }));
    } else if (kind === "diagnostics.run") {
      if (Object.keys(args).some((key) => key !== "check") || (args.check !== "doctor" && args.check !== "product")) throw new Error("Diagnostico invalido.");
      sidecar.send({ type: kind, ...base, check: args.check });
    } else {
      throw new Error("Peticion de vista invalida.");
    }
  });
  on(IPC.mission, (payload) => {
    const record = plainRecord(payload);
    if (record.kind !== "mission.get" || Object.keys(plainRecord(record.args)).length > 0) throw new Error("Peticion de mision invalida.");
    sidecar.send({ type: "mission.get", conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-mission-${randomUUID()}` });
  });
  on(IPC.review, (payload) => {
    const record = plainRecord(payload);
    const args = plainRecord(record.args);
    const id = optionalId(record.requestId) ?? `desktop-review-${randomUUID()}`;
    if (record.kind === "review.get") {
      if (Object.keys(args).length > 0) throw new Error("Campos de revision invalidos.");
      sidecar.send({ type: "review.get", conversation_id: conversationIdFrom(record), id });
      return;
    }
    if (record.kind !== "review.worktree.remove") throw new Error("Peticion de revision invalida.");
    if (Object.keys(args).some((key) => !["target", "approval_id", "confirmation_token"].includes(key))) throw new Error("Campos de limpieza de worktree invalidos.");
    const target = optionalString(args.target, 600);
    if (!target) throw new Error("Worktree a borrar invalido.");
    const request: BridgeRequest = { type: "review.worktree.remove", conversation_id: conversationIdFrom(record), id, target };
    const approvalId = optionalString(args.approval_id, 200); const confirmationToken = optionalString(args.confirmation_token, 200);
    if ((approvalId === undefined) !== (confirmationToken === undefined)) throw new Error("La confirmacion del borrado esta incompleta.");
    assignOptional(request, "approval_id", approvalId); assignOptional(request, "confirmation_token", confirmationToken);
    sidecar.send(request);
  });
  const settingsConfirmFields = ["prepare", "approval_id", "confirmation_token"];
  const settingsConfirmation = (args: Record<string, unknown>): Record<string, unknown> => {
    if (args.prepare === true && args.approval_id === undefined && args.confirmation_token === undefined) {
      return { prepare: true };
    }
    if (args.prepare === undefined && typeof args.approval_id === "string"
        && /^hgrant_[a-zA-Z0-9_-]{32}$/.test(args.approval_id)
        && typeof args.confirmation_token === "string" && args.confirmation_token.length <= 100) {
      return { approval_id: args.approval_id, confirmation_token: args.confirmation_token };
    }
    throw new Error("El cambio requiere preparar y confirmar el plan.");
  };
  on(IPC.cloudPolicy, (payload) => {
    const record = plainRecord(payload);
    const kind = record.kind;
    if (kind !== "cloud.policy.get" && kind !== "cloud.policy.set") throw new Error("Peticion de politica cloud invalida.");
    const args = plainRecord(record.args);
    const allowed = kind === "cloud.policy.get" ? ["project_id"] : ["project_id", "enabled", "consent_version", ...settingsConfirmFields];
    if (Object.keys(args).some((key) => !allowed.includes(key))) throw new Error("Campos de politica cloud invalidos.");
    const fields: Record<string, unknown> = {};
    if (args.project_id !== undefined) {
      if (typeof args.project_id !== "string" || !/^[a-f0-9]{24}$/.test(args.project_id)) throw new Error("Proyecto cloud invalido.");
      fields.project_id = args.project_id;
    }
    if (kind === "cloud.policy.set") {
      if (typeof args.enabled !== "boolean" || typeof args.consent_version !== "string" || !args.consent_version || args.consent_version.length > 100) throw new Error("Consentimiento cloud invalido.");
      fields.enabled = args.enabled;
      fields.consent_version = args.consent_version;
      Object.assign(fields, settingsConfirmation(args));
    }
    sidecar.send({ type: kind, conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-cloud-policy-${randomUUID()}`, ...fields } as BridgeRequest);
  });
  on(IPC.isolation, (payload) => {
    const record = plainRecord(payload);
    const kind = record.kind;
    if (kind !== "isolation.get" && kind !== "isolation.set") throw new Error("Peticion de aislamiento invalida.");
    const args = plainRecord(record.args);
    const fields: Record<string, unknown> = {};
    if (kind === "isolation.set") {
      const names = ["mode", "provider", "image", "memory", "cpus", "pids_limit", "session", "host_on_approval"];
      const given = Object.keys(args).filter((key) => !settingsConfirmFields.includes(key));
      if (given.length === 0 || given.some((key) => !names.includes(key))) throw new Error("Campos de aislamiento invalidos.");
      const choice = (value: unknown, options: readonly string[]) => typeof value === "string" && options.includes(value);
      const text = (value: unknown, cap: number) => typeof value === "string" && value.length > 0 && value.length <= cap && !/[\u0000-\u001f\u007f]/.test(value);
      if (args.mode !== undefined && !choice(args.mode, SANDBOX_MODES)) throw new Error("Modo de aislamiento invalido.");
      if (args.provider !== undefined && !choice(args.provider, SANDBOX_PROVIDERS)) throw new Error("Proveedor de aislamiento invalido.");
      if (args.session !== undefined && !choice(args.session, SANDBOX_SESSIONS)) throw new Error("Sesion de aislamiento invalida.");
      if (args.image !== undefined && !text(args.image, 200)) throw new Error("Imagen de aislamiento invalida.");
      if (args.memory !== undefined && !text(args.memory, 20)) throw new Error("Memoria de aislamiento invalida.");
      if (args.cpus !== undefined && !text(args.cpus, 20)) throw new Error("CPUs de aislamiento invalidas.");
      if (args.pids_limit !== undefined && (!Number.isInteger(args.pids_limit) || Number(args.pids_limit) < 16 || Number(args.pids_limit) > 32768)) throw new Error("Limite de procesos invalido.");
      if (args.host_on_approval !== undefined && typeof args.host_on_approval !== "boolean") throw new Error("Eleccion de ejecucion en el equipo invalida.");
      for (const key of given) fields[key] = args[key];
      Object.assign(fields, settingsConfirmation(args));
    } else if (Object.keys(args).length > 0) {
      throw new Error("isolation.get no admite campos.");
    }
    sidecar.send({ type: kind, conversation_id: conversationIdFrom(record), id: optionalId(record.requestId) ?? `desktop-isolation-${randomUUID()}`, ...fields } as BridgeRequest);
  });
  on(IPC.runTool, (payload) => {
    const record = plainRecord(payload);
    const args = plainRecord(record.args);
    if (JSON.stringify(args).length > MAX_TEXT) throw new Error("Argumentos de herramienta demasiado grandes.");
    const request: BridgeRequest = { type: "tool.run", id: optionalId(record.requestId) ?? `desktop-tool-${randomUUID()}`, conversation_id: conversationIdFrom(record), name: requiredId(record.name, "name"), args };
    const approvalId = optionalId(record.approvalId); const confirmationToken = optionalString(record.confirmationToken, 500); const turnId = optionalId(record.turnId);
    if ((approvalId || confirmationToken || turnId) && (!approvalId || !turnId)) throw new Error("La aprobacion de herramienta no tiene identidad server-owned completa.");
    assignOptional(request, "approval_id", approvalId); assignOptional(request, "confirmation_token", confirmationToken); assignOptional(request, "turn_id", turnId);
    sidecar.send(request);
  });
  on(IPC.cancelSearch, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "search.cancel", conversation_id: conversationIdFrom(record), search_id: requiredId(record.searchId, "searchId") });
  });

  handle(IPC.currentState, () => ({ state: sidecar.state, stateReason: sidecar.status.reason, ready: sidecar.lastReadyEvent, logs: sidecar.recentLogEvents, workspace: options.getWorkspace?.() ?? null } satisfies SidecarSnapshot));
  handle(IPC.getWorkspace, () => options.getWorkspace?.() ?? null);
  handle(IPC.pickWorkspace, async () => {
    const selected = await pickDirectories("Selecciona un workspace", true);
    if (selected === null) return null;
    await options.setWorkspace?.(selected);
    return selected;
  });
  handle(IPC.pickDirectory, () => pickDirectories("Selecciona una carpeta", false));
  handle(IPC.pickLibraryPackage, async (_event, payload) => {
    const record = plainRecord(payload);
    if (Object.keys(record).some((key) => !["conversationId", "kind", "requestId"].includes(key)) || (record.kind !== "extra" && record.kind !== "skill" && record.kind !== "plugin")) throw new Error("Paquete invalido.");
    const conversationId = conversationIdFrom(record);
    const id = requiredId(record.requestId, "requestId");
    const archive = await pickZipArchive(record.kind === "extra" ? "Instala un extra" : record.kind === "plugin" ? "Instala un plugin" : "Instala una Skill");
    if (archive === null) return null;
    sidecar.send({ type: "library.action.prepare", conversation_id: conversationId, id, action: record.kind === "extra" ? "install_extra" : record.kind === "plugin" ? "install_plugin" : "install_skill", archive_path: archive });
    return true;
  });
  handle(IPC.pickReleaseDownload, async (_event, payload) => {
    const record = plainRecord(payload);
    if (Object.keys(record).some((key) => !["conversationId", "requestId"].includes(key))) throw new Error("Descarga invalida.");
    const conversationId = conversationIdFrom(record);
    const id = requiredId(record.requestId, "requestId");
    const directory = await pickDirectories("Elige la carpeta donde guardar el instalador", true);
    if (directory === null) return null;
    sidecar.send(releaseDestinationRequest({ conversation_id: conversationId, id }, directory));
    return true;
  });
  handle(IPC.stagePickedFiles, async (_event, payload) => {
    const conversationId = conversationIdFrom(plainRecord(payload));
    const result = await showOpenFiles();
    return result.length === 0 ? [] : stagePaths(sidecar, conversationId, result, "picker");
  });
  handle(IPC.stageDroppedFiles, (_event, payload) => {
    const record = plainRecord(payload);
    return stagePaths(sidecar, conversationIdFrom(record), stringPaths(record.paths), "drop");
  });
  handle(IPC.stageClipboardImage, async (_event, payload) => {
    const conversationId = conversationIdFrom(plainRecord(payload));
    const png = await readClipboardPng(clipboard);
    const directory = await fs.promises.mkdtemp(path.join(app.getPath("temp"), "nexo-clipboard-"));
    const filename = path.join(directory, "clipboard.png");
    try {
      await fs.promises.chmod(directory, 0o700).catch(() => undefined);
      await fs.promises.writeFile(filename, png, { flag: "wx", mode: 0o600 });
      return await stagePaths(sidecar, conversationId, [filename], "clipboard");
    } finally {
      await fs.promises.rm(directory, { recursive: true, force: true }).catch(() => undefined);
    }
  });
  handle(IPC.attachmentThumbnail, (_event, payload) => {
    const record = plainRecord(payload);
    return waitForAttachmentThumbnail(
      sidecar,
      conversationIdFrom(record),
      requiredId(record.attachmentId, "attachmentId"),
      boundedInteger(record.maxEdge ?? 512, "maxEdge", 32, MAX_THUMBNAIL_EDGE),
    );
  });

  return {
    dispose(): void {
      for (const { channel, listener } of listeners) ipcMain.removeListener(channel, listener);
      for (const channel of handles) ipcMain.removeHandler(channel);
      sidecar.off("event", trackRuntime);
      for (const wait of new Set(pendingStageWaits.get(sidecar)?.values() ?? [])) wait.abort();
    },
  };
}

export interface RendererBridge { dispose(): void }
export function forwardSidecarToRenderer(sidecar: Sidecar, getWebContents: () => WebContents | null): RendererBridge {
  const onEvent = (event: BridgeEvent): void => {
    const target = getWebContents();
    if (target && !target.isDestroyed()) target.send(IPC.event, event);
  };
  const onState = (_state: SidecarState, status: SidecarStatus): void => {
    const target = getWebContents();
    if (target && !target.isDestroyed()) target.send(IPC.sidecarState, status);
  };
  sidecar.on("event", onEvent);
  sidecar.on("state", onState);
  return { dispose: () => { sidecar.off("event", onEvent); sidecar.off("state", onState); } };
}

type OnBinder = (channel: string, handler: (payload: unknown) => void) => void;
function bindConversationOnly(on: OnBinder, channel: string, type: "conversation.activate" | "conversation.get" | "conversation.archive" | "conversation.restore", sidecar: Sidecar): void {
  on(channel, (payload) => sidecar.send({ type, conversation_id: conversationIdFrom(plainRecord(payload)) }));
}
function bindAttachmentRemove(on: OnBinder, channel: string, sidecar: Sidecar): void {
  on(channel, (payload) => {
    const record = plainRecord(payload);
    sidecar.send({ type: "attachment.remove", id: `desktop-attachment-${randomUUID()}`, conversation_id: conversationIdFrom(record), attachment_id: requiredId(record.attachmentId, "attachmentId") });
  });
}
function sendAttachmentAction(sidecar: Sidecar, type: "attachment.open" | "attachment.reveal" | "attachment.extraction", payload: unknown): void {
  const record = plainRecord(payload);
  sidecar.send({ type, id: `desktop-attachment-${randomUUID()}`, conversation_id: conversationIdFrom(record), attachment_id: requiredId(record.attachmentId, "attachmentId") });
}
function sendPathRequest(sidecar: Sidecar, type: "working_directory.add" | "project.open", payload: unknown): void {
  const record = plainRecord(payload);
  const request: Extract<BridgeRequest, { type: "working_directory.add" | "project.open" }> = { type, id: `desktop-path-${randomUUID()}`, conversation_id: conversationIdFrom(record), path: requiredString(record.path, "path", 32_768) };
  const approvalId = optionalId(record.approvalId); const confirmationToken = optionalString(record.confirmationToken, 500); const turnId = optionalId(record.turnId);
  if ((approvalId || confirmationToken || turnId) && (!approvalId || !turnId)) throw new Error("La aprobacion de ruta no tiene identidad server-owned completa.");
  assignOptional(request, "approval_id", approvalId); assignOptional(request, "confirmation_token", confirmationToken); assignOptional(request, "turn_id", turnId);
  sidecar.send(request);
}
async function stagePaths(sidecar: Sidecar, conversationId: ConversationId, paths: string[], source: "picker" | "drop" | "clipboard"): Promise<AttachmentRef[]> {
  const safePaths = await validateStagePaths(paths);
  if (sidecar.state !== "ready") throw new Error("El runtime no esta listo para importar adjuntos.");
  const operationId = `desktop-stage-${randomUUID()}`;
  return waitForAttachmentResult(sidecar, conversationId, operationId, safePaths, source);
}

export function waitForAttachmentResult(
  sidecar: Sidecar,
  conversationId: ConversationId,
  operationId: string,
  paths: string[],
  source: "picker" | "drop" | "clipboard" = "drop",
  // Solo pruebas pueden inyectar un deadline. Produccion espera un terminal,
  // desconexion o cancelacion humana: el tamano/velocidad no invalidan un stage.
  timeoutMs?: number,
): Promise<AttachmentRef[]> {
  return new Promise<AttachmentRef[]>((resolve, reject) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let registered = false;
    const waitKey = stageWaitKey(conversationId, operationId);
    let serverOperationId: string | null = null;
    let serverWaitKey: string | null = null;
    let cancellationRequested = false;
    const cleanup = (): void => {
      if (timer !== undefined) clearTimeout(timer);
      sidecar.off("event", listener);
      sidecar.off("state", stateListener);
      if (registered) {
        unregisterPendingStageWait(sidecar, waitKey);
        if (serverWaitKey !== null) unregisterPendingStageWait(sidecar, serverWaitKey);
      }
    };
    const completeCancellation = (): void => {
      if (serverOperationId === null) return;
      try {
        sidecar.send({ type: "attachment.cancel", id: operationId, conversation_id: conversationId, operation_id: serverOperationId });
      } finally {
        cleanup();
        reject(new Error("Importacion de adjuntos cancelada por el usuario."));
      }
    };
    const requestCancellation = (): void => {
      cancellationRequested = true;
      // El backend asigna el ID durable en su ACK. Antes de recibirlo no se
      // puede cancelar sin adivinar un ID renderer-owned que el servidor rechaza.
      completeCancellation();
    };
    const abort = (): void => {
      cleanup();
      reject(new Error("Importacion de adjuntos cancelada por el cierre de la aplicacion."));
    };
    const pendingWait: PendingStageWait = { requestCancellation, abort };
    const listener = (event: BridgeEvent): void => {
      if (event.type === "ack" && event.id === operationId && event.conversation_id === conversationId) {
        try {
          const receivedOperationId = requiredId(event.operation_id, "operation_id");
          if (serverOperationId !== null && serverOperationId !== receivedOperationId) {
            throw new Error("El servidor cambio el operation_id de la importacion.");
          }
          if (serverOperationId === null) {
            serverOperationId = receivedOperationId;
            serverWaitKey = stageWaitKey(conversationId, serverOperationId);
            if (!registerPendingStageWait(sidecar, serverWaitKey, pendingWait)) {
              throw new Error("operation_id de adjunto ya esta asociado a otra importacion.");
            }
          }
          if (cancellationRequested) completeCancellation();
        } catch (error) {
          cleanup();
          reject(error instanceof Error ? error : new Error("ACK de adjunto invalido."));
        }
      } else if (event.type === "attachment.staged" && event.id === operationId && event.operation_id === serverOperationId && event.conversation_id === conversationId) {
        try {
          if (!event.attachments.every((attachment) => attachment.conversation_id === conversationId)) throw new Error("Un adjunto no pertenece a la conversacion.");
          const attachments = event.attachments.map(publicAttachment);
          cleanup(); resolve(attachments);
        } catch (error) {
          cleanup(); reject(error instanceof Error ? error : new Error("Respuesta de adjuntos invalida."));
        }
      } else if (event.type === "error" && event.id === operationId && event.conversation_id === conversationId && (serverOperationId === null || event.operation_id === serverOperationId)) {
        cleanup(); reject(new Error(event.message));
      }
    };
    const stateListener = (state: SidecarState): void => {
      if (state !== "ready") { cleanup(); reject(new Error("El runtime se desconecto durante la importacion.")); }
    };
    if (timeoutMs !== undefined) timer = setTimeout(() => {
      cancellationRequested = true;
      if (serverOperationId !== null) {
        try { sidecar.send({ type: "attachment.cancel", id: operationId, conversation_id: conversationId, operation_id: serverOperationId }); } catch { /* sidecar ya no disponible */ }
      }
      cleanup(); reject(new Error("Timeout de prueba importando adjuntos; cancelacion solicitada."));
    }, timeoutMs);
    sidecar.on("event", listener);
    sidecar.on("state", stateListener);
    if (!registerPendingStageWait(sidecar, waitKey, pendingWait)) {
      cleanup(); reject(new Error("Ya existe una importacion pendiente con ese operation_id.")); return;
    }
    registered = true;
    try {
      sidecar.send({ type: "attachment.stage", id: operationId, conversation_id: conversationId, operation_id: operationId, items: paths.map((source_path) => ({ source_path, source })) });
    } catch (error) {
      cleanup();
      reject(error instanceof Error ? error : new Error("No se pudo iniciar la importacion."));
    }
  });
}
export function cancelAttachmentOperation(sidecar: Sidecar, conversationId: ConversationId, operationId: string): void {
  pendingStageWaits.get(sidecar)?.get(stageWaitKey(conversationId, operationId))?.requestCancellation();
}
export function waitForAttachmentThumbnail(
  sidecar: Sidecar,
  conversationId: ConversationId,
  attachmentId: string,
  maxEdge = 512,
  timeoutMs = THUMBNAIL_TIMEOUT_MS,
): Promise<AttachmentThumbnailEvent["thumbnail"]> {
  const requestId = `desktop-thumbnail-${randomUUID()}`;
  return new Promise((resolve, reject) => {
    const cleanup = (): void => { clearTimeout(timer); sidecar.off("event", listener); sidecar.off("state", stateListener); };
    const listener = (event: BridgeEvent): void => {
      if (event.type === "attachment.thumbnail.result" && event.id === requestId && event.conversation_id === conversationId && event.attachment_id === attachmentId) {
        cleanup();
        try {
          const thumbnail = publicThumbnail(event.thumbnail);
          if ((thumbnail.width ?? 0) > maxEdge || (thumbnail.height ?? 0) > maxEdge) throw new Error("La miniatura excede el maximo solicitado.");
          resolve(thumbnail);
        } catch (error) { reject(error); }
      } else if (event.type === "error" && event.id === requestId && event.conversation_id === conversationId) {
        cleanup(); reject(new Error(event.message));
      }
    };
    const stateListener = (state: SidecarState): void => {
      if (state !== "ready") { cleanup(); reject(new Error("El runtime se desconecto durante la miniatura.")); }
    };
    const timer = setTimeout(() => { cleanup(); reject(new Error("Timeout solicitando miniatura.")); }, timeoutMs);
    sidecar.on("event", listener);
    sidecar.on("state", stateListener);
    try {
      sidecar.send({ type: "attachment.thumbnail", id: requestId, conversation_id: conversationId, attachment_id: attachmentId });
    } catch (error) {
      cleanup(); reject(error instanceof Error ? error : new Error("No se pudo solicitar la miniatura."));
    }
  });
}
export async function validateStagePaths(values: string[]): Promise<string[]> {
  if (values.length < 1 || values.length > MAX_ATTACHMENT_IDS) throw new Error("Cantidad de adjuntos fuera de limite.");
  const unique = [...new Set(values.map((value) => path.resolve(value)))];
  for (const value of unique) {
    const stat = await fs.promises.stat(value).catch(() => { throw new Error("El adjunto no esta disponible."); });
    if (!stat.isFile()) throw new Error("Adjunto invalido.");
  }
  return unique;
}
function publicAttachment(value: AttachmentRef): AttachmentRef {
  const normalized = normalizeAttachmentRef(value);
  if (!normalized) throw new Error("AttachmentRef publico invalido.");
  return normalized;
}
function stageWaitKey(conversationId: ConversationId, operationId: string): string { return `${conversationId}\u0000${operationId}`; }
function assertPendingApproval(
  approvals: Map<ConversationId, { turnId: string; jobId: string; submitted: boolean }>,
  conversationId: ConversationId,
  turnId: string,
  jobId: string,
): void {
  const pending = approvals.get(conversationId);
  if (!pending || pending.submitted || pending.turnId !== turnId || pending.jobId !== jobId) {
    throw new Error("La aprobacion no coincide con la solicitud pendiente del servidor.");
  }
}
function approvalJobId(value: unknown): string {
  if (value === undefined || value === null || value === "") return "";
  return requiredId(value, "jobId");
}
function registerPendingStageWait(sidecar: Sidecar, key: string, wait: PendingStageWait): boolean {
  const waits = pendingStageWaits.get(sidecar) ?? new Map<string, PendingStageWait>();
  if (waits.has(key)) return false;
  waits.set(key, wait);
  pendingStageWaits.set(sidecar, waits);
  return true;
}
function unregisterPendingStageWait(sidecar: Sidecar, key: string): void {
  const waits = pendingStageWaits.get(sidecar);
  waits?.delete(key);
  if (waits?.size === 0) pendingStageWaits.delete(sidecar);
}
function publicThumbnail(value: AttachmentThumbnailEvent["thumbnail"]): AttachmentThumbnailEvent["thumbnail"] {
  const mimeType = requiredString(value.mime_type, "mime_type", 100);
  if (!mimeType.startsWith("image/")) throw new Error("Formato de miniatura invalido.");
  const dataBase64 = requiredString(value.data_base64, "data_base64", MAX_THUMBNAIL_BASE64);
  if (!/^[A-Za-z0-9+/]*={0,2}$/u.test(dataBase64)) throw new Error("Miniatura invalida.");
  const decodedBytes = Math.floor(dataBase64.length * 3 / 4) - (dataBase64.endsWith("==") ? 2 : dataBase64.endsWith("=") ? 1 : 0);
  if (decodedBytes > 256 * 1024) throw new Error("Miniatura excede el limite.");
  return {
    mime_type: mimeType,
    data_base64: dataBase64,
    ...(value.width !== undefined ? { width: boundedInteger(value.width, "width", 1, MAX_THUMBNAIL_EDGE) } : {}),
    ...(value.height !== undefined ? { height: boundedInteger(value.height, "height", 1, MAX_THUMBNAIL_EDGE) } : {}),
  };
}
/** Lectura minima del portapapeles de Electron >= 44 (API asincrona W3C). */
export interface ClipboardReader {
  read(): Promise<Array<{ readonly types: readonly string[]; getType(type: string): Promise<unknown> }>>;
}

/** PNG del portapapeles, o error en espanol si no hay imagen utilizable. */
export async function readClipboardPng(reader: ClipboardReader): Promise<Buffer> {
  const items = await reader.read();
  const item = items.find((entry) => entry.types.includes("image/png"));
  if (item === undefined) throw new Error("El portapapeles no contiene una imagen.");
  const payload = await item.getType("image/png");
  if (typeof (payload as Partial<Blob> | null)?.arrayBuffer !== "function") throw new Error("El portapapeles no contiene una imagen.");
  const png = Buffer.from(await (payload as Blob).arrayBuffer());
  if (png.length === 0) throw new Error("Imagen de portapapeles vacia.");
  return png;
}
// Adjuntos: se mantiene el defaultPath de Electron (Descargas desde la 43),
// origen habitual de los archivos que se adjuntan.
async function showOpenFiles(): Promise<string[]> {
  const parent = BrowserWindow.getFocusedWindow();
  const options: Electron.OpenDialogOptions = { title: "Adjunta archivos", properties: ["openFile", "multiSelections"] };
  const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
  return result.canceled ? [] : result.filePaths;
}
async function pickZipArchive(title: string): Promise<string | null> {
  const parent = BrowserWindow.getFocusedWindow();
  const options: Electron.OpenDialogOptions = { title, properties: ["openFile"], filters: [{ name: "ZIP", extensions: ["zip"] }] };
  const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
  return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0] ?? null;
}
async function pickDirectories(title: string, create: boolean): Promise<string | null> {
  const parent = BrowserWindow.getFocusedWindow();
  const properties: Electron.OpenDialogOptions["properties"] = create ? ["openDirectory", "createDirectory"] : ["openDirectory"];
  // Desde Electron 43 el dialogo sin defaultPath abre Descargas; para elegir
  // carpeta de trabajo o proyecto el punto de partida natural es el home.
  const options: Electron.OpenDialogOptions = { title, properties, defaultPath: app.getPath("home") };
  const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
  return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0] ?? null;
}
function plainRecord(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("Payload IPC invalido.");
  return value as Record<string, unknown>;
}
function conversationIdFrom(record: Record<string, unknown>): ConversationId { return requiredId(record.conversationId, "conversationId"); }
function requiredId(value: unknown, field: string): string {
  const text = requiredString(value, field, MAX_CONVERSATION_ID_LENGTH);
  if (!/^[A-Za-z0-9][A-Za-z0-9._:-]*$/u.test(text)) throw new Error(`${field} invalido.`);
  return text;
}
function requiredModelTargetId(value: unknown): string {
  const text = requiredString(value, "modelId", 512);
  const lower = text.toLowerCase();
  if (!/^[A-Za-z0-9][A-Za-z0-9._:/+-]*$/u.test(text)
    || text.includes("://") || text.includes(":/") || text.includes("..")
    || /(?:^|[/:])[a-z]:/iu.test(text)
    || /(?:^|[/])(?:home|users|tmp|var|etc|private|opt|root)(?:[/]|$)/iu.test(text)
    || /(?:^|[/])(?:file|https?|ftp|mailto|javascript|data|blob):/iu.test(lower)
    || /\b(?:bearer|token|api[_-]?key|authorization|password|secret|credential)\b/iu.test(text)) throw new Error("modelId invalido.");
  return text;
}
function credentialNameFrom(value: unknown): string {
  const name = requiredString(value, "credentialName", 64);
  if (!/^[A-Z][A-Z0-9_]{2,63}$/u.test(name)) throw new Error("Nombre de credencial invalido.");
  return name;
}
function requiredSecret(value: unknown): string {
  if (typeof value !== "string" || value.length === 0 || value.length > 512) throw new Error("Clave invalida.");
  return value;
}
function optionalId(value: unknown): string | undefined { return value === undefined || value === null || value === "" ? undefined : requiredId(value, "id"); }
function requiredString(value: unknown, field: string, max: number, allowEmpty = false): string {
  if (typeof value !== "string" || value.length > max || (!allowEmpty && value.trim().length === 0)) throw new Error(`${field} invalido.`);
  return value;
}
function optionalString(value: unknown, max: number): string | undefined { return value === undefined || value === null || value === "" ? undefined : requiredString(value, "string", max); }
function boundedInteger(value: unknown, field: string, min: number, max: number): number {
  if (!Number.isInteger(value) || Number(value) < min || Number(value) > max) throw new Error(`${field} invalido.`);
  return Number(value);
}
function stringIds(value: unknown, field: string, max: number): string[] {
  if (!Array.isArray(value) || value.length > max) throw new Error(`${field} invalido.`);
  return [...new Set(value.map((item) => requiredId(item, field)))];
}
function stringPaths(value: unknown): string[] {
  if (!Array.isArray(value) || value.length > MAX_ATTACHMENT_IDS) throw new Error("paths invalido.");
  return value.map((item) => requiredString(item, "path", 32_768));
}
function permissionMode(value: unknown): PermissionMode {
  if (value === "ask" || value === "accept_edits" || value === "automatic") return value;
  throw new Error("Modo de permisos invalido.");
}
function assignOptional<T extends object, K extends keyof T>(target: T, key: K, value: T[K] | undefined): void { if (value !== undefined) target[key] = value; }
function validationMessage(error: unknown): string { return error instanceof Error ? error.message : "Payload IPC invalido."; }
