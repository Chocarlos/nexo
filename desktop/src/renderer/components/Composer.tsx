import type * as React from "react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { selectBusy, useNexoStore } from "../store";
import { Chip } from "../ui";
import { cx } from "../ui/cx";
import { AttachmentList, safeAttachmentName } from "./AttachmentList";
import { AttachmentExtraction, type AttachmentExtractionData } from "./AttachmentExtraction";
import { composerScope, mergeInserted, useComposerBus } from "./composerBus";
import { commandQuery, CommandPalette, filterPublicCommands } from "./CommandPalette";
import { AttachMenu, ModeChip, ModelEffortChip, PermissionChip, type PermissionModeValue } from "./ComposerControls";
import { isOpaqueAttachmentId, MAX_ATTACHMENT_IDS } from "./experienceTypes";
import type {
  AttachmentOperationViewModel,
  AttachmentViewModel,
  EffortLevel,
  PublicCommandDescriptor,
} from "./experienceTypes";
import { ATTACHMENT_EXTRACTION_EDIT_FEATURE, type AttachmentRef, type ModelTarget, type MissionMode } from "../../shared/protocol";
import { updateAttachmentExtraction } from "./attachmentExtractionRuntime";
import "./composer.css";
import { ContextUsage } from "./ContextUsage";

const MAX_HEIGHT = 200;
const OPERATION_STATUSES = ["pending", "running", "completed", "failed", "cancelled"] as const;
// Mensajes de estado que el adapter puede mostrar; cualquier otro texto se oculta.
const PUBLIC_OPERATION_MESSAGES = ["Preparando", "Copiando", "Extrayendo", "Finalizando", "Cancelando"] as const;
const SUGGESTION_KEYS = ["suggestion1", "suggestion2", "suggestion3"] as const;

export interface ComposerViewProps {
  readonly draftScope?: string;
  readonly contextUsedTokens?: number | null;
  readonly contextLimitTokens?: number | null;
  readonly missionMode?: MissionMode;
  /** false cuando el handshake vigente no anuncia mission_mode: el chip no se pinta. */
  readonly showMissionMode?: boolean;
  readonly missionModeEnforced?: boolean;
  readonly onMissionModeChange?: (mode: MissionMode | undefined) => void;
  readonly busy: boolean;
  readonly turnInFlight: boolean;
  readonly attachments: readonly AttachmentViewModel[];
  readonly attachmentExtractions?: Readonly<Record<string, AttachmentExtractionData>>;
  readonly attachmentOperations?: readonly AttachmentOperationViewModel[];
  readonly commands: readonly PublicCommandDescriptor[];
  readonly effort: string;
  readonly effortEnabled?: boolean;
  readonly attachmentInputEnabled?: boolean;
  readonly permissionMode?: PermissionModeValue;
  readonly modelId?: string;
  readonly models?: readonly ModelTarget[];
  readonly showInitialSuggestions?: boolean;
  readonly fileSuggestions?: readonly string[];
  /** "conversation" (por defecto): 2 filas y sugerencias como chips. "home": 3 filas, fila superior `topChips` y sin sugerencias. */
  readonly variant?: "conversation" | "home";
  /** Chips de contexto (proyecto, carpeta...) sobre el cuadro de texto; solo se pintan si se pasan. */
  readonly topChips?: React.ReactNode;
  readonly onSend: (text: string, attachmentIds: readonly string[]) => void;
  readonly onCancel: () => void;
  // El renderer entrega File intactos. El adapter seguro resuelve cada origen
  // fuera de React y crea una operacion persistente de attachment.stage.
  readonly onPickAttachments: () => void | Promise<void>;
  readonly onStageDroppedFiles?: (files: readonly File[]) => void | Promise<void>;
  readonly onStageClipboardImage?: () => void | Promise<void>;
  /** Si se pasa, el menu + ofrece «Añadir carpeta de trabajo». */
  readonly onAddWorkingDirectory?: () => void | Promise<void>;
  readonly onRemoveAttachment: (attachmentId: string) => void;
  readonly onOpenAttachment?: (attachmentId: string) => void;
  readonly onRevealAttachment?: (attachmentId: string) => void;
  readonly onRequestExtraction?: (attachmentId: string) => void;
  /** Solo si el runtime anuncio `attachment_extraction_edit`: guarda la correccion del texto extraido. */
  readonly onCorrectExtraction?: (attachmentId: string, preview: string, expectedRevision: number) => Promise<void>;
  readonly onEffortChange: (effort: EffortLevel) => void;
  readonly onCancelAttachmentOperation?: (operationId: string) => void | Promise<void>;
  readonly onPermissionModeChange?: (mode: PermissionModeValue) => void;
  readonly onModelChange?: (modelId: string) => void;
  /** Hay un cambio de modelo o esfuerzo pedido que el runtime aun no confirmo. */
  readonly pendingChange?: boolean;
  readonly onSearchFileMentions?: (query: string) => void;
}

export function ComposerView({
  draftScope,
  contextUsedTokens,
  contextLimitTokens,
  missionMode,
  showMissionMode = true,
  missionModeEnforced = false,
  onMissionModeChange,
  busy,
  turnInFlight,
  attachments,
  attachmentExtractions = {},
  attachmentOperations = [],
  commands,
  effort,
  effortEnabled = true,
  attachmentInputEnabled = true,
  permissionMode,
  modelId,
  models = [],
  showInitialSuggestions = true,
  fileSuggestions = [],
  variant = "conversation",
  topChips,
  onSend,
  onCancel,
  onPickAttachments,
  onStageDroppedFiles,
  onStageClipboardImage,
  onAddWorkingDirectory,
  onRemoveAttachment,
  onOpenAttachment,
  onRevealAttachment,
  onRequestExtraction,
  onCorrectExtraction,
  onEffortChange,
  onCancelAttachmentOperation,
  onPermissionModeChange,
  onModelChange,
  pendingChange = false,
  onSearchFileMentions,
}: ComposerViewProps) {
  const { t } = useTranslation("conversation");
  const [localText, setLocalText] = useState("");
  const scopedText = useComposerBus((state) => draftScope ? state.drafts[draftScope] ?? "" : null);
  const text = draftScope ? scopedText ?? "" : localText;
  const setText = useCallback((value: React.SetStateAction<string>) => {
    if (draftScope) useComposerBus.getState().setDraft(draftScope, value);
    else setLocalText(value);
  }, [draftScope]);
  const [activeCommand, setActiveCommand] = useState(0);
  const [dismissedQuery, setDismissedQuery] = useState<string | null>(null);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const paletteId = useId().replace(/:/g, "-");
  const keyboardHintId = `${paletteId}-keyboard-hint`;
  const isHome = variant === "home";
  const query = commandQuery(text);
  const visibleCommands = useMemo(
    () => query === null ? [] : filterPublicCommands(commands, query),
    [commands, query],
  );
  const paletteOpen = query !== null && dismissedQuery !== query && commands.length > 0;

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, MAX_HEIGHT)}px`;
  }, [text]);

  useEffect(() => {
    setActiveCommand(0);
  }, [query]);

  useEffect(() => {
    if (!onSearchFileMentions) return;
    const match = text.match(/(?:^|\s)@([^\s@]*)$/);
    const timer = window.setTimeout(() => onSearchFileMentions(match?.[1] ?? ""), 220);
    return () => window.clearTimeout(timer);
  }, [onSearchFileMentions, text]);

  const attachmentIds = attachments.map(({ id }) => id).filter(isOpaqueAttachmentId).slice(0, MAX_ATTACHMENT_IDS);
  const commandName = text.trim().split(/\s+/u, 1)[0]?.toLowerCase();
  const isHostCommand = commands.some((command) => command.available && command.name.toLowerCase() === commandName);
  const canSend = !busy && (text.trim().length > 0 || attachmentIds.length > 0);
  const attachmentsAllowed = !busy && attachmentInputEnabled;

  const submit = () => {
    if (!canSend) return;
    // Explicit catalog commands are host actions. Keep the selected files for
    // the next message; attaching their context would turn this into model input.
    onSend(text.trim(), isHostCommand ? [] : attachmentIds);
    setText("");
    setDismissedQuery(null);
  };

  // Texto insertado desde fuera (composerBus): se anade sin enviar y el foco queda al final.
  const insertRequest = useComposerBus((state) => state.request);
  const consumeInsert = useComposerBus((state) => state.consume);
  const caretToEnd = useRef(false);
  // StrictMode (main.tsx) vuelve a ejecutar el efecto al montar con el mismo cierre:
  // sin este guardia una peticion pendiente al montar se insertaria dos veces.
  const appliedInsertId = useRef<number | null>(null);
  useEffect(() => {
    if (!insertRequest || appliedInsertId.current === insertRequest.id) return;
    appliedInsertId.current = insertRequest.id;
    if (insertRequest.scope !== undefined && insertRequest.scope !== draftScope) {
      consumeInsert(insertRequest.id);
      return;
    }
    setText((current) => mergeInserted(current, insertRequest.text));
    setDismissedQuery(null);
    caretToEnd.current = true;
    consumeInsert(insertRequest.id);
  }, [insertRequest, consumeInsert, draftScope, setText]);
  useEffect(() => {
    if (!caretToEnd.current) return;
    caretToEnd.current = false;
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
  }, [text]);

  const focusInput = () => window.requestAnimationFrame(() => textareaRef.current?.focus());

  const insertCommand = (command: PublicCommandDescriptor) => {
    setText(`${command.name}${command.arguments.length > 0 ? " " : ""}`);
    setDismissedQuery(command.name.replace(/^\//, "").toLocaleLowerCase("es"));
    focusInput();
  };

  const stageDroppedFiles = async (files: readonly File[]) => {
    if (!attachmentsAllowed || !onStageDroppedFiles || files.length === 0) return;
    setAttachmentError(null);
    try {
      const acceptedFiles = files.slice(0, Math.max(0, MAX_ATTACHMENT_IDS - attachments.length));
      if (acceptedFiles.length === 0) return;
      await onStageDroppedFiles(acceptedFiles);
    } catch {
      setAttachmentError(t("composer.errorAttach"));
    }
  };

  // Ejecuta una accion de adjuntos mostrando un mensaje seguro (nunca el error crudo).
  const guarded = async (action: (() => void | Promise<void>) | undefined, errorKey: string) => {
    if (!action) return;
    setAttachmentError(null);
    try {
      await action();
    } catch {
      setAttachmentError(t(errorKey));
    }
  };
  const pickAttachments = () => guarded(onPickAttachments, "composer.errorPicker");
  const pasteNativeImage = () => guarded(onStageClipboardImage, "composer.errorClipboard");
  const addWorkingDirectory = () => guarded(onAddWorkingDirectory, "composer.errorDirectory");
  const cancelAttachmentOperation = (operationId: string) => guarded(
    onCancelAttachmentOperation && (() => onCancelAttachmentOperation(operationId)),
    "composer.errorCancelOperation",
  );

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "u") {
      event.preventDefault();
      if (attachmentsAllowed) void pickAttachments();
      return;
    }
    if (paletteOpen && event.key === "Escape") {
      event.preventDefault();
      setDismissedQuery(query);
      return;
    }
    if (paletteOpen && visibleCommands.length > 0) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 1 : -1;
        setActiveCommand((current) => (current + delta + visibleCommands.length) % visibleCommands.length);
        return;
      }
      if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        setActiveCommand(event.key === "Home" ? 0 : visibleCommands.length - 1);
        return;
      }
      if (event.key === "Enter" || event.key === "Tab") {
        event.preventDefault();
        const command = visibleCommands[activeCommand];
        if (command) insertCommand(command);
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  const showSuggestions = !isHome && showInitialSuggestions && !busy && text.length === 0 && attachments.length === 0;
  const placeholder = busy
    ? t("composer.placeholderBusy")
    : isHome ? t("composer.placeholderHome") : t("composer.placeholder");

  return (
    <section
      className={cx("cmp-root", isHome && "cmp-root--home home-composer")}
      aria-label={t("composer.region")}
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes("Files")) event.preventDefault();
      }}
      onDrop={(event) => {
        event.preventDefault();
        if (!attachmentsAllowed || !onStageDroppedFiles) return;
        void stageDroppedFiles(Array.from(event.dataTransfer.files));
      }}
    >
      {showSuggestions ? (
        <div className="cmp-suggest" role="group" aria-label={t("composer.suggestionsLabel")}>
          {SUGGESTION_KEYS.map((key) => {
            const suggestion = t(`composer.${key}`);
            return (
              <Chip
                key={key}
                onPress={() => {
                  setText(suggestion);
                  focusInput();
                }}
              >
                {suggestion}
              </Chip>
            );
          })}
        </div>
      ) : null}
      <div className="cmp-anchor">
        {paletteOpen && query !== null ? (
          <div className="pop cmp-pop">
            <CommandPalette
              id={paletteId}
              commands={commands}
              query={query}
              activeIndex={activeCommand}
              onActivate={setActiveCommand}
              onSelect={insertCommand}
            />
          </div>
        ) : null}
        {fileSuggestions.length > 0 ? (
          <ul className="pop cmp-pop cmp-mentions" aria-label={t("composer.mentionsLabel")}>
            {fileSuggestions.map((path) => (
              <li key={path}>
                <button
                  type="button"
                  className="cmp-opt"
                  onClick={() => {
                    setText((current) => current.replace(/@[^\s@]*$/, () => `@${JSON.stringify(path)} `));
                    onSearchFileMentions?.("");
                    focusInput();
                  }}
                >
                  {path}
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <div className={cx("cmp", busy && "is-busy")}>
          {topChips ? <div className="cmp-top">{topChips}</div> : null}
          {attachmentOperations.length > 0 ? (
            <ul className="attachment-operations" aria-label={t("composer.operationsLabel")} tabIndex={0}>
              {attachmentOperations.slice(0, MAX_ATTACHMENT_IDS).map((operation) => {
                const progress = operation.progress === null
                  ? null
                  : Math.max(0, Math.min(100, operation.progress));
                const cancellable = operation.status === "pending" || operation.status === "running";
                const operationLabel = safeAttachmentName(operation.itemLabel);
                const message = operation.statusMessage?.trim();
                const publicStatusMessage = message && (PUBLIC_OPERATION_MESSAGES as readonly string[]).includes(message)
                  ? t(`composer.operationMessage.${message}`)
                  : null;
                const status = OPERATION_STATUSES.includes(operation.status) ? operation.status : "pending";
                return (
                  <li className="attachment-operation" key={operation.operationId}>
                    <span className="attachment-operation__item">{operationLabel}</span>
                    <span className="attachment-operation__status">
                      {t(`composer.operationStatus.${status}`)}
                      {publicStatusMessage ? ` · ${publicStatusMessage}` : ""}
                    </span>
                    <progress
                      max={100}
                      value={progress ?? undefined}
                      aria-label={t("composer.operationProgress", { name: operationLabel })}
                    />
                    {progress !== null ? <output>{Math.round(progress)}%</output> : null}
                    {cancellable && onCancelAttachmentOperation && isOpaqueAttachmentId(operation.operationId) ? (
                      <button
                        type="button"
                        className="btn sm ghost"
                        onClick={() => void cancelAttachmentOperation(operation.operationId)}
                        aria-label={t("composer.operationCancel", { name: operationLabel })}
                      >
                        {t("composer.operationCancelShort")}
                      </button>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
          <AttachmentList
            attachments={attachments}
            onRemove={onRemoveAttachment}
            onOpen={onOpenAttachment}
            onReveal={onRevealAttachment}
            onRequestExtraction={onRequestExtraction}
          />
          {attachments.slice(0, MAX_ATTACHMENT_IDS).map((attachment) => Object.hasOwn(attachmentExtractions, attachment.id) ? (
            <AttachmentExtraction
              key={attachment.id}
              name={safeAttachmentName(attachment.name)}
              extraction={attachmentExtractions[attachment.id]}
              editor={onCorrectExtraction ? {
                save: (preview, expectedRevision) => onCorrectExtraction(attachment.id, preview, expectedRevision),
                ...(onRequestExtraction ? { reload: () => onRequestExtraction(attachment.id) } : {}),
              } : null}
            />
          ) : null)}
          {/* Campo de texto con autocompletado (ARIA 1.2): un textarea no admite role=combobox y el
              patron 1.1 de contenedor con rol esta retirado y mal soportado por los lectores. El textarea
              queda como textbox con aria-autocomplete/aria-controls/aria-activedescendant (validos en
              textbox); como textbox no admite aria-expanded, la apertura y el numero de opciones se
              anuncian en la region de estado de abajo. */}
          <textarea
            id={isHome ? "prompt-home" : undefined}
            ref={textareaRef}
            className="cmp-input"
            value={text}
            onChange={(event) => {
              setText(event.target.value);
              setDismissedQuery(null);
            }}
            onKeyDown={onKeyDown}
            onPaste={(event) => {
              const files = Array.from(event.clipboardData.files);
              if (files.length > 0) {
                event.preventDefault();
                if (attachmentsAllowed && onStageDroppedFiles) void stageDroppedFiles(files);
                return;
              }
              const imageHint = Array.from(event.clipboardData.types).some((type) => type.startsWith("image/"))
                || Array.from(event.clipboardData.items).some((item) => item.type.startsWith("image/"));
              if (files.length === 0 && imageHint && attachmentsAllowed && onStageClipboardImage) {
                event.preventDefault();
                void pasteNativeImage();
              }
            }}
            rows={isHome ? 3 : 2}
            disabled={busy}
            placeholder={placeholder}
            aria-label={t("composer.label")}
            aria-describedby={keyboardHintId}
            aria-autocomplete="list"
            aria-controls={paletteOpen ? paletteId : undefined}
            aria-activedescendant={paletteOpen && visibleCommands[activeCommand] ? `${paletteId}-option-${activeCommand}` : undefined}
          />
          <span id={keyboardHintId} className="sr">{t("composer.keyboardHint")}</span>
          <span className="sr" role="status">
            {paletteOpen
              ? visibleCommands.length > 0
                ? t("composer.palette.status", { count: visibleCommands.length })
                : t(commands.some((command) => command.available) ? "composer.palette.statusEmpty" : "composer.palette.statusUnavailable")
              : ""}
          </span>
          <div className="cmp-bar">
            <div className="cmp-controls">
              <AttachMenu
                disabled={busy}
                attachEnabled={attachmentInputEnabled}
                onPick={() => void pickAttachments()}
                onPasteImage={onStageClipboardImage ? () => void pasteNativeImage() : undefined}
                onAddDirectory={onAddWorkingDirectory ? () => void addWorkingDirectory() : undefined}
              />
              {permissionMode && onPermissionModeChange ? (
                <PermissionChip value={permissionMode} onChange={onPermissionModeChange} />
              ) : null}
              {showMissionMode ? <ModeChip value={missionMode} onChange={onMissionModeChange} disabled={busy} enforced={missionModeEnforced} /> : null}
              <ContextUsage used={contextUsedTokens} limit={contextLimitTokens} />
            </div>
            {/* La ayuda ocupa solo el hueco libre de la fila y se oculta entera si no cabe (composer.css). */}
            <span className="meta cmp-hint"><span className="meta">{t(isHostCommand && attachmentIds.length > 0 ? "composer.commandAttachmentsRetained" : "composer.hint")}</span></span>
            <div className="cmp-actions" role="group" aria-label={t("composer.actionsLabel")}>
              <ModelEffortChip
                effort={effort}
                effortDisabled={!effortEnabled || busy}
                onEffortChange={onEffortChange}
                modelId={modelId}
                models={models}
                onModelChange={onModelChange}
                pending={pendingChange}
              />
              {turnInFlight ? (
                <button type="button" className="send stop" onClick={onCancel} title={t("composer.stop")} aria-label={t("composer.stop")}>
                  <svg className="ic" viewBox="0 0 24 24" aria-hidden="true">
                    <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none" />
                  </svg>
                </button>
              ) : (
                <button type="button" className="send" onClick={submit} disabled={!canSend} title={t("composer.send")} aria-label={t("composer.send")}>
                  <svg className="ic" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M12 19V5M5.5 11.5 12 5l6.5 6.5" />
                  </svg>
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
      {attachmentError ? <p className="cmp-error" role="alert">{attachmentError}</p> : null}
    </section>
  );
}

export type ComposerProps = Pick<ComposerViewProps, "variant" | "topChips"> & { onSent?: () => void };

export function Composer({ variant, topChips, onSent }: ComposerProps = {}) {
  const setMissionMode = useNexoStore((state) => state.setMissionMode);
  const modeEnabled = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.mission_mode === 1);
  const modeEnforced = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.mission_mode_limits === 1);
  const busy = useNexoStore(selectBusy);
  const activeConversationId = useNexoStore((state) => state.activeConversationId);
  const conversation = useNexoStore((state) => state.activeConversationId
    ? state.conversationsById[state.activeConversationId]
    : undefined);
  const sendChat = useNexoStore((state) => state.sendChat);
  const cancelActive = useNexoStore((state) => state.cancelActive);
  const searchFileMentions = useNexoStore((state) => state.searchFileMentions);
  const setPermissionMode = useNexoStore((state) => state.setPermissionMode);
  const attachFiles = useNexoStore((state) => state.attachFiles);
  const stageDroppedFiles = useNexoStore((state) => state.stageDroppedFiles);
  const stageClipboardImage = useNexoStore((state) => state.stageClipboardImage);
  const addWorkingDirectory = useNexoStore((state) => state.addWorkingDirectory);
  const removeAttachment = useNexoStore((state) => state.removeAttachment);
  const requestAttachmentExtraction = useNexoStore((state) => state.requestAttachmentExtraction);
  const extractionEditEnabled = useNexoStore((state) => state.sidecarState === "ready" && (state.capabilities?.features as Record<string, unknown> | undefined)?.[ATTACHMENT_EXTRACTION_EDIT_FEATURE] === 1);
  const cancelAttachmentOperation = useNexoStore((state) => state.cancelAttachmentOperation);
  const setEffort = useNexoStore((state) => state.setEffort);
  const setModel = useNexoStore((state) => state.setModel);

  const attachments = useMemo(
    () => conversation
      ? conversation.attachmentOrder
        .map((id) => conversation.attachments[id])
        .filter((attachment): attachment is AttachmentRef => attachment !== undefined)
        .map(attachmentToViewModel)
      : [],
    [conversation],
  );
  const attachmentOperations = useMemo(
    () => conversation ? Object.entries(conversation.attachmentOperations)
      .filter(([, operation]) => !operation.finished || !["completed", "cancelled"].includes(operation.status))
      .reverse()
      .sort(([, left], [, right]) => Number(left.finished) - Number(right.finished))
      .map(([operationId, operation]) => ({
      operationId,
      itemLabel: operation.items[operation.itemIndex]?.displayName ?? `Adjunto ${operation.itemIndex + 1}`,
      progress: operation.currentPercentage ?? operation.percentage,
      status: operationStatus(operation.status),
      statusMessage: operationStatusMessage(operation.status),
      })) : [],
    [conversation],
  );

  return (
    <ComposerView
      draftScope={activeConversationId ? composerScope(activeConversationId, conversation?.summary.primary_working_directory, conversation?.summary.project_id) : undefined}
      missionMode={modeEnabled ? conversation?.selectedMissionMode : undefined}
      showMissionMode={modeEnabled}
      missionModeEnforced={modeEnforced}
      contextUsedTokens={conversation?.latestTurnDetails?.details.context_used_tokens}
      contextLimitTokens={conversation?.latestTurnDetails?.details.context_limit_tokens}
      onMissionModeChange={modeEnabled ? setMissionMode : undefined}
      variant={variant}
      topChips={topChips}
      busy={busy}
      turnInFlight={conversation?.turnInFlight ?? false}
      attachments={attachments}
      attachmentExtractions={conversation?.attachmentExtractions}
      attachmentOperations={attachmentOperations}
      commands={conversation?.commands ?? []}
      effort={conversation?.effort ?? conversation?.summary.reasoning_effort ?? "none"}
      effortEnabled={Boolean(activeConversationId)}
      attachmentInputEnabled={Boolean(activeConversationId)}
      permissionMode={conversation?.permissionMode}
      modelId={conversation?.summary.model_target_id}
      models={withCurrentModel(conversation?.models ?? [], conversation?.model ?? null)}
      showInitialSuggestions={(conversation?.messages.length ?? 0) === 0}
      fileSuggestions={conversation?.searchSuggestions ?? []}
      onSend={(text, attachmentIds) => {
        sendChat(text, [...attachmentIds]);
        onSent?.();
      }}
      onCancel={cancelActive}
      onPickAttachments={async () => { await attachFiles(); }}
      onStageDroppedFiles={async (files) => { await stageDroppedFiles(files); }}
      onStageClipboardImage={async () => { await stageClipboardImage(); }}
      onAddWorkingDirectory={activeConversationId ? async () => { await addWorkingDirectory(); } : undefined}
      onRemoveAttachment={removeAttachment}
      onRequestExtraction={requestAttachmentExtraction}
      onCorrectExtraction={extractionEditEnabled && activeConversationId ? async (attachmentId, preview, expectedRevision) => { await updateAttachmentExtraction(activeConversationId, attachmentId, preview, expectedRevision); } : undefined}
      onCancelAttachmentOperation={cancelAttachmentOperation}
      onEffortChange={(effort) => { if (activeConversationId) setEffort(activeConversationId, effort); }}
      onPermissionModeChange={setPermissionMode}
      onModelChange={(modelId) => { if (activeConversationId) setModel(activeConversationId, modelId); }}
      pendingChange={Boolean(conversation?.pendingModelId) || Boolean(conversation?.pendingEffort)}
      onSearchFileMentions={searchFileMentions}
    />
  );
}

function attachmentToViewModel(attachment: AttachmentRef): AttachmentViewModel {
  const extractionStatus = normalizeExtractionStatus(attachment.extraction_status);
  return {
    id: attachment.attachment_id,
    name: attachment.display_name,
    kind: attachment.mime_type.toLocaleLowerCase().startsWith("image/") ? "image" : "document",
    mimeType: attachment.mime_type,
    extractionStatus,
  };
}

function normalizeExtractionStatus(value: string): AttachmentViewModel["extractionStatus"] {
  switch (value) {
    case "pending":
    case "extracted":
    case "truncated":
    case "metadata_only":
    case "unsupported":
    case "failed":
      return value;
    default:
      return "failed";
  }
}

function operationStatus(value: string): AttachmentOperationViewModel["status"] {
  if (value === "completed" || value === "failed" || value === "cancelled") return value;
  return value === "copying" || value === "extracting" || value === "rolling_back" ? "running" : "pending";
}

function operationStatusMessage(value: string): string | undefined {
  if (value === "copying") return "Copiando";
  if (value === "extracting") return "Extrayendo";
  if (value === "rolling_back") return "Cancelando";
  return undefined;
}

/**
 * Si el catalogo de modelos aun no llego (o no incluye el modelo activo) pero el runtime
 * ya informo `model.changed`, se usa ese modelo para mostrar su display_name en el chip
 * en vez del target_id crudo (p. ej. `qwen-local`).
 */
function withCurrentModel<T extends { target_id: string }>(models: T[], current: T | null): T[] {
  if (!current || models.some((model) => model.target_id === current.target_id)) return models;
  return [...models, current];
}
