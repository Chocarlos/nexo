import type {
  AttachmentRef,
  AttachmentThumbnailEvent,
  BridgeEvent,
  ConversationId,
  PermissionMode,
  ReasoningEffort,
  MissionMode,
  GraphRequest,
} from "../shared/protocol";

export type SidecarState = "starting" | "ready" | "reconnecting" | "down";
export type AttachmentThumbnail = AttachmentThumbnailEvent["thumbnail"];

export interface NexoBridgeApi {
  sendChat(conversationId: ConversationId, text: string, attachmentIds?: string[], missionMode?: MissionMode): void;
  approve(conversationId: ConversationId, turnId: string, jobId: string, token?: string): void;
  reject(conversationId: ConversationId, turnId: string, jobId: string): void;
  cancel(conversationId: ConversationId, turnId: string): void;
  requestStatus(conversationId: ConversationId): void;
  listConversations(includeArchived?: boolean): void;
  createConversation(title?: string): void;
  activateConversation(conversationId: ConversationId): void;
  requestConversation(conversationId: ConversationId): void;
  requestHistory?(conversationId: ConversationId, before?: string, limit?: number, requestId?: string): string;
  renameConversation(conversationId: ConversationId, title: string): void;
  archiveConversation(conversationId: ConversationId): void;
  restoreConversation(conversationId: ConversationId): void;
  deleteConversation(conversationId: ConversationId, confirmation: string, expectedUpdatedAt: string): void;
  listModels(conversationId: ConversationId): void;
  setModel(conversationId: ConversationId, modelId: string): void;
  setEffort(conversationId: ConversationId, effort: ReasoningEffort): void;
  listCommands(conversationId: ConversationId): void;
  listCredentials(conversationId: ConversationId): void;
  setCredential(conversationId: ConversationId, credentialName: string, secret: string): void;
  deleteCredential(conversationId: ConversationId, credentialName: string): void;
  setParallelism(limit: number): void;
  removeAttachment(conversationId: ConversationId, attachmentId: string): void;
  cancelAttachment(conversationId: ConversationId, operationId: string): void;
  getAttachmentThumbnail(conversationId: ConversationId, attachmentId: string, maxEdge?: number): Promise<AttachmentThumbnail>;
  openAttachment(conversationId: ConversationId, attachmentId: string): void;
  revealAttachment(conversationId: ConversationId, attachmentId: string): void;
  requestAttachmentExtraction(conversationId: ConversationId, attachmentId: string): void;
  /** Feature `attachment_extraction_edit`. Devuelve el id de la peticion; la respuesta llega por el flujo de eventos. */
  requestAttachmentExtractionUpdate?(conversationId: ConversationId, attachmentId: string, preview: string, expectedRevision: number, requestId?: string): string;
  setPermission(
    conversationId: ConversationId,
    mode: PermissionMode,
    warningAccepted?: boolean,
    apply?: "interrupt_now" | "next_turn",
  ): void;
  addWorkingDirectory(conversationId: ConversationId, path: string, approvalId?: string, confirmationToken?: string, turnId?: string): void;
  openAsProject(conversationId: ConversationId, path: string, approvalId?: string, confirmationToken?: string, turnId?: string): void;
  runTool(
    conversationId: ConversationId,
    name: string,
    args?: Record<string, unknown>,
    approvalId?: string,
    confirmationToken?: string,
    turnId?: string,
    requestId?: string,
  ): string;
  cancelSearch(conversationId: ConversationId, searchId: string): void;
  requestGraph?(conversationId: ConversationId, kind: GraphRequest["type"], args?: Record<string, unknown>, requestId?: string): string;
  requestResponseMode?(conversationId: ConversationId, kind: "mode.get" | "mode.set", args?: Record<string, unknown>, requestId?: string): string;
  requestView?(conversationId: ConversationId, kind: "approval.list" | "approval.get" | "approval.action" | "mission.resume" | "mission.cancel" | "memory.action" | "model.action" | "release.channel" | "proc.subscribe" | "proc.unsubscribe" | "mission.subagents.get" | "proc.list" | "patch.list" | "mission.list" | "mission.report.get" | "memory.get" | "observability.get" | "library.get" | "library.skill.set" | "diagnostics.get" | "diagnostics.run" | "diagnostics.action" | "library.action.prepare" | "library.action.commit", requestId?: string, args?: Record<string, unknown>): string;
  requestMission?(conversationId: ConversationId, requestId?: string): string;
  requestReview?(conversationId: ConversationId, kind: "review.get" | "review.worktree.remove", args?: Record<string, unknown>, requestId?: string): string;
  requestCloudPolicy?(conversationId: ConversationId, kind: "cloud.policy.get" | "cloud.policy.set", args?: Record<string, unknown>, requestId?: string): string;
  requestIsolation?(conversationId: ConversationId, kind: "isolation.get" | "isolation.set", args?: Record<string, unknown>, requestId?: string): string;
  onEvent(handler: (event: BridgeEvent) => void): () => void;
  onSidecarState(handler: (state: SidecarState, reason?: string | null) => void): () => void;
  stagePickedFiles(conversationId: ConversationId): Promise<AttachmentRef[]>;
  /** Dialogo nativo de ZIP; el proceso principal envia library.action.prepare con la ruta. null = cancelado. */
  pickLibraryPackage?(conversationId: ConversationId, kind: "extra" | "skill" | "plugin", requestId: string): Promise<true | null>;
  /** Dialogo nativo de carpeta para el instalador del canal de actualizaciones; el proceso principal envia la ruta al host. null = cancelado. */
  pickReleaseDownload?(conversationId: ConversationId, requestId: string): Promise<true | null>;
  stageDroppedFiles(conversationId: ConversationId, files: readonly File[]): Promise<AttachmentRef[]>;
  stageClipboardImage(conversationId: ConversationId): Promise<AttachmentRef[]>;
  pickWorkspace(): Promise<string | null>;
  getWorkspace(): Promise<string | null>;
  /** Tema efectivo para pintar la zona de controles nativos de la ventana (main valida el valor). */
  setChromeTheme?(theme: "dark" | "light"): void;
  /** Plataforma del proceso; ausente en el preview de navegador (sin Electron). */
  readonly platform?: "win32" | "darwin" | "linux" | "other";
  pickDirectory(): Promise<string | null>;
}

export function getBridge(): NexoBridgeApi | undefined {
  return (globalThis as unknown as { nexo?: NexoBridgeApi }).nexo;
}
