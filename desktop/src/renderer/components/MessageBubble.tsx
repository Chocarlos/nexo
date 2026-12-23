// Un mensaje de la transcripcion (direccion visual v1, Conversacion.dc.html):
// - usuario: burbuja a la derecha con hora y boton copiar;
// - Nexo: SIN burbuja; fila de pasos del turno, respuesta en Markdown (o borrador en
//   vivo mientras llegan tokens), indicador «pensando» con la fase real y filas `.act`
//   para cancelaciones/errores y para las decisiones de aprobacion del turno;
// - error: fila `.act` en --bad.
// El componente esta memoizado: un token nuevo solo re-renderiza el mensaje que cambia.
import { memo, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { AttachmentRef } from "../../shared/protocol";
import { Ic } from "../shell/Ic";
import { useNexoStore, type AssistantMessage, type ChatMessage, type ErrorMessage, type UserMessage } from "../store";
import { useUiStore } from "../uiStore";
import { ApprovalDecisionRows } from "./InlineApproval";
import { AttachmentList } from "./AttachmentList";
import type { AttachmentViewModel } from "./experienceTypes";
import { Markdown } from "./Markdown";
import { PhasePill } from "./PhasePill";
import { TokenStream } from "./TokenStream";
import { TurnSteps } from "./TurnSteps";

export type UserMessageView = Omit<UserMessage, "attachment_refs"> & {
  readonly attachment_refs?: readonly AttachmentRef[];
  readonly attachments?: readonly AttachmentViewModel[];
};

export type ChatMessageView = Exclude<ChatMessage, UserMessage> | UserMessageView;

export interface MessageBubbleProps {
  readonly message: ChatMessageView;
  /** Conversacion a la que pertenece el mensaje; habilita las filas de decisiones del turno. */
  readonly conversationId?: string;
  readonly onOpenAttachment?: (attachmentId: string) => void;
  readonly onRevealAttachment?: (attachmentId: string) => void;
  /** Presente solo en el ultimo turno fallido o cancelado: reenvia el mensaje del usuario. */
  readonly onRetry?: () => void;
}

export const MessageBubble = memo(function MessageBubble({ message, conversationId, onOpenAttachment, onRevealAttachment, onRetry }: MessageBubbleProps) {
  if (message.kind === "user") {
    return <UserTurn message={message} onOpenAttachment={onOpenAttachment} onRevealAttachment={onRevealAttachment} />;
  }
  if (message.kind === "error") return <ErrorRow message={message} />;
  return <AssistantTurn message={message} conversationId={conversationId} onRetry={onRetry} />;
});

function attachmentRefToViewModel(attachment: AttachmentRef): AttachmentViewModel {
  const status = attachment.extraction_status;
  return {
    id: attachment.attachment_id,
    name: attachment.display_name,
    kind: attachment.mime_type.toLocaleLowerCase().startsWith("image/") ? "image" : "document",
    mimeType: attachment.mime_type,
    extractionStatus: status === "pending" || status === "extracted" || status === "truncated"
      || status === "metadata_only" || status === "unsupported" || status === "failed"
      ? status
      : "failed",
  };
}

/** Los mensajes restaurados del historial usan un indice como createdAt: no es una hora. */
function clockOf(createdAt: number, language: string): string | null {
  if (!Number.isFinite(createdAt) || createdAt < 1e12) return null;
  try {
    return new Date(createdAt).toLocaleTimeString(language, { hour: "2-digit", minute: "2-digit" });
  } catch {
    return null;
  }
}

function UserTurn({ message, onOpenAttachment, onRevealAttachment }: { message: UserMessageView; onOpenAttachment?: (id: string) => void; onRevealAttachment?: (id: string) => void }) {
  const { t, i18n } = useTranslation("chat");
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const attachments = message.attachments ?? (message.attachment_refs ?? []).map(attachmentRefToViewModel);
  const time = clockOf(message.createdAt, i18n.language);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(message.text);
      setCopied(true);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), 1200);
    } catch {
      // el portapapeles puede estar bloqueado; se ignora en silencio
    }
  };

  return (
    <div className="cv-turn cv-turn-user">
      <div className="cv-bubble">
        {message.text ? <div className="cv-bubble-text">{message.text}</div> : null}
        <AttachmentList attachments={attachments} readonly onOpen={onOpenAttachment} onReveal={onRevealAttachment} />
        {message.rejected ? <span className="pill warn">{t("user.notSent")}</span> : null}
      </div>
      {time || message.text ? (
        <div className="cv-user-meta">
          {time ? <span className="meta" title={t("user.sentAt", { time })}>{time}</span> : null}
          {message.text ? (
            <button type="button" className="ib xs" aria-label={t("user.copy")} title={copied ? t("user.copied") : t("user.copy")} onClick={copy}>
              <Ic name={copied ? "check" : "copy"} size="s" />
            </button>
          ) : null}
          {copied ? <span className="sr" role="status">{t("user.copied")}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

function ErrorRow({ message }: { message: ErrorMessage }) {
  const { t } = useTranslation("chat");
  return (
    <div className="cv-turn">
      <div className="act cv-act is-bad" role="group" aria-label={t("turn.error")}>
        <Ic name="alert" style={{ color: "var(--bad)" }} />
        <span className="cv-act-text">{message.text}</span>
      </div>
    </div>
  );
}

function AssistantTurn({ message, conversationId, onRetry }: { message: AssistantMessage; conversationId?: string; onRetry?: () => void }) {
  const { t } = useTranslation("chat");
  const effort = useNexoStore((s) => (message.streaming && s.activeConversationId ? s.conversationsById[s.activeConversationId]?.effort ?? null : null));
  const pendingApproval = useNexoStore((s) => Boolean(conversationId && s.conversationsById[conversationId]?.pendingApproval?.turn_id === message.turnId));
  const navigate = useUiStore((s) => s.navigate);
  const openReviewPatch = useUiStore((s) => s.openReviewPatch);
  const errorOutcome = message.outcome !== undefined && message.outcome !== "ok" && message.outcome !== "needs_input";
  const failed = message.abandoned || message.status === "error" || message.status === "cancelled" || errorOutcome;
  const review = failed && Boolean(message.reviewPatchId);
  const diagnostic = failed && message.recoveryActions?.includes("view_diagnostic");
  const retry = onRetry && failed && (message.outcome === undefined || message.recoveryActions?.includes("retry"));
  const hasDraft = message.draftText.length > 0;
  return (
    <div className={`cv-turn cv-turn-nexo${message.abandoned ? " is-abandoned" : ""}`}>
      <TurnSteps phases={message.phases} startedAt={message.startedAt} endedAt={message.endedAt} />

      {message.finalText !== null ? (
        <Markdown text={message.finalText} />
      ) : message.streaming ? (
        hasDraft ? (
          <div className="cv-md cv-draft"><TokenStream text={message.draftText} /></div>
        ) : null
      ) : hasDraft ? (
        // Turno terminado sin message autoritativo (p. ej. error): borrador estatico, sin caret.
        <div className="cv-md cv-draft">{message.draftText}</div>
      ) : null}

      {message.streaming ? <PhasePill phase={message.phase} effort={effort} /> : null}

      {message.abandoned ? (
        <div className="act cv-act" role="group" aria-label={t("turn.cancelled")}>
          <Ic name="x" style={{ color: "var(--tx3)" }} />
          <span>{t("turn.cancelled")}</span>
        </div>
      ) : message.status === "error" || errorOutcome ? (
        <div className="act cv-act is-bad" role="group" aria-label={t("turn.failed")}>
          <Ic name="alert" style={{ color: "var(--bad)" }} />
          <span>{t("turn.failed")}</span>
        </div>
      ) : message.status === "cancelled" ? (
        <div className="act cv-act" role="group" aria-label={t("turn.interrupted")}>
          <Ic name="x" style={{ color: "var(--tx3)" }} />
          <span>{t("turn.interrupted")}</span>
        </div>
      ) : null}

      {!message.streaming && (retry || diagnostic || review || pendingApproval) ? (
        <div className="cv-retry-row">
          {retry ? <button type="button" className="btn sm cv-retry" onClick={onRetry}>
            <Ic name="refresh" size="s" />
            {t("turn.retry")}
          </button> : null}
          {review ? <button type="button" className="btn sm" onClick={() => {
            if (conversationId && message.reviewPatchId) openReviewPatch(conversationId, message.reviewPatchId);
          }}>{t("turn.reviewPatch")}</button> : null}
          {diagnostic ? <button type="button" className="btn sm" onClick={() => navigate("diagnostics")}>{t("turn.viewDiagnostic")}</button> : null}
          {pendingApproval ? <button type="button" className="btn sm" onClick={() => navigate("inbox")}>{t("turn.openApprovals")}</button> : null}
        </div>
      ) : null}

      {conversationId ? <ApprovalDecisionRows conversationId={conversationId} turnId={message.turnId} /> : null}
    </div>
  );
}
