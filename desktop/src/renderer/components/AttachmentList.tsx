import { useTranslation } from "react-i18next";
import { isOpaqueAttachmentId, MAX_ATTACHMENT_IDS, type AttachmentViewModel } from "./experienceTypes";
import { Button, IconButton } from "../ui";
import "./attachments.css";

const SAFE_DATA_IMAGE = /^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/=]+$/i;
const MAX_INLINE_THUMBNAIL_LENGTH = 512_000;

export function protocolSafeThumbnailUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  return url.length <= MAX_INLINE_THUMBNAIL_LENGTH && SAFE_DATA_IMAGE.test(url) ? url : null;
}

export interface AttachmentListProps {
  readonly attachments: readonly AttachmentViewModel[];
  readonly readonly?: boolean;
  readonly onRemove?: (attachmentId: string) => void;
  readonly onOpen?: (attachmentId: string) => void;
  readonly onReveal?: (attachmentId: string) => void;
  readonly onRequestExtraction?: (attachmentId: string) => void;
}

function statusTone(status: AttachmentViewModel["extractionStatus"]): "bad" | "ok" | "mut" {
  return status === "failed" ? "bad" : status === "extracted" ? "ok" : "mut";
}

function boundedText(value: string, limit: number): string {
  return value.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/gi, " ").trim().slice(0, limit);
}

/** Nombre visible seguro. Con fallback "" quien llama pone su propio texto traducido. */
export function safeAttachmentName(value: string, fallback = "Adjunto"): string {
  const leaf = value.split(/[\\/]/).filter(Boolean).at(-1) ?? "";
  return boundedText(leaf, 120) || fallback;
}

export function AttachmentList({ attachments, readonly = false, onRemove, onOpen, onReveal, onRequestExtraction }: AttachmentListProps) {
  const { t } = useTranslation("attachments");
  if (attachments.length === 0) return null;
  const visibleAttachments = attachments.slice(0, MAX_ATTACHMENT_IDS);
  return (
    <ul className={`attachment-list${readonly ? " attachment-list--readonly" : ""}`} aria-label={t("listLabel")}>
      {visibleAttachments.map((attachment) => {
        const thumbnail = attachment.kind === "image" ? protocolSafeThumbnailUrl(attachment.thumbnailUrl) : null;
        const displayName = safeAttachmentName(attachment.name, "") || t("unnamed");
        const actionsAllowed = isOpaqueAttachmentId(attachment.id);
        return (
          <li className="attachment-card card" key={attachment.id}>
            {thumbnail ? <img className="attachment-card__thumbnail" src={thumbnail} alt="" /> : (
              <span className="attachment-card__document" aria-hidden="true"><span className="mono">{attachment.kind === "image" ? t("imageType") : t("documentType")}</span></span>
            )}
            <span className="attachment-card__content">
              <span className="attachment-card__name" title={displayName}>{displayName}</span>
              {/* La región viva lleva el estado (`is-*`) y el tono del pill en el mismo nodo:
                  así los lectores de pantalla y los tests ven un único elemento de estado. */}
              <span
                className={`pill ${statusTone(attachment.extractionStatus)} attachment-status is-${attachment.extractionStatus}`}
                role="status"
                aria-live="polite"
                aria-atomic="true"
              >
                {attachment.extractionMessage
                  ? boundedText(attachment.extractionMessage, 160)
                  : t(`status.${attachment.extractionStatus}`)}
              </span>
            </span>
            <span className="attachment-card__actions">
              {actionsAllowed && onRequestExtraction ? <Button size="sm" variant="ghost" onPress={() => onRequestExtraction(attachment.id)} aria-label={t("extractNamed", { name: displayName })}>{t("extract")}</Button> : null}
              {actionsAllowed && onOpen ? <Button size="sm" variant="ghost" onPress={() => onOpen(attachment.id)} aria-label={t("openNamed", { name: displayName })}>{t("open")}</Button> : null}
              {actionsAllowed && onReveal ? <Button size="sm" variant="ghost" onPress={() => onReveal(attachment.id)} aria-label={t("revealNamed", { name: displayName })}>{t("reveal")}</Button> : null}
              {actionsAllowed && !readonly && onRemove ? <IconButton size="xs" icon="x" label={t("removeNamed", { name: displayName })} onPress={() => onRemove(attachment.id)} /> : null}
            </span>
          </li>
        );
      })}
      {attachments.length > visibleAttachments.length ? (
        <li className="attachment-list__overflow meta" role="status">{t("overflow", { count: attachments.length - visibleAttachments.length })}</li>
      ) : null}
    </ul>
  );
}
