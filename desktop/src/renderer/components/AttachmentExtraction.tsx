import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { attachmentArtifactOf, MAX_EXTRACTION_CORRECTION_CHARS } from "../../shared/protocol";
import { Button, Pill } from "../ui";
import { classifyExtractionUpdateError, type ExtractionUpdateFailure, type RejectedReason } from "./attachmentExtractionRuntime";
import "./attachments.css";

export interface AttachmentExtractionData {
  readonly status?: unknown;
  readonly text?: unknown;
  readonly display_name?: unknown;
  readonly mime_type?: unknown;
  readonly size_bytes?: unknown;
  readonly extractor?: unknown;
  readonly degraded?: unknown;
  readonly degraded_reason?: unknown;
  readonly warnings?: unknown;
  readonly artifact?: unknown;
}

/** Capacidad de correccion: solo se pasa si el runtime anuncio `attachment_extraction_edit`. */
export interface AttachmentExtractionEditor {
  /** Guarda la correccion sobre `expectedRevision`; rechaza con el error del runtime. */
  readonly save: (preview: string, expectedRevision: number) => Promise<void>;
  /** Vuelve a pedir la extraccion (tras un conflicto, para obtener la revision vigente). */
  readonly reload?: () => void;
}

export interface AttachmentExtractionProps {
  readonly extraction: AttachmentExtractionData | null | undefined;
  readonly name?: string;
  readonly editor?: AttachmentExtractionEditor | null;
}

// Solo los estados que el runtime documenta tienen traducción; cualquier otro se muestra
// como texto saneado, nunca como clave i18n arbitraria.
const KNOWN_STATUSES = new Set(["pending", "extracted", "truncated", "metadata_only", "unsupported", "failed"]);
const VIEW_TEXT_LIMIT = 40_000;

function safeText(value: unknown, limit: number): string {
  if (typeof value !== "string") return "";
  return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f‪-‮⁦-⁩]/g, " ").slice(0, limit).trim();
}

type Notice = { readonly kind: "ok"; readonly revision: number } | { readonly kind: "error"; readonly failure: ExtractionUpdateFailure; readonly reason: RejectedReason | null };

export function AttachmentExtraction({ extraction, name, editor }: AttachmentExtractionProps) {
  const { t } = useTranslation("attachments");
  const artifact = attachmentArtifactOf(extraction as Record<string, unknown> | null | undefined);
  const canEdit = Boolean(editor && artifact);
  const [mode, setMode] = useState<"view" | "edit">("view");
  const [draft, setDraft] = useState("");
  const [baseRevision, setBaseRevision] = useState(0);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const editorId = useId();
  const hintId = `${editorId}-hint`;
  const counterId = `${editorId}-counter`;
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  // Foco: al entrar en edicion va al campo; al salir vuelve al boton Editar.
  const previousMode = useRef(mode);
  useEffect(() => {
    if (previousMode.current !== mode) {
      (mode === "edit" ? textareaRef.current : editButtonRef.current)?.focus();
      previousMode.current = mode;
    }
  }, [mode]);

  if (!extraction) return null;
  const text = safeText(extraction.text, VIEW_TEXT_LIMIT);
  const status = safeText(extraction.status, 40);
  const warnings = Array.isArray(extraction.warnings)
    ? extraction.warnings.map((warning) => safeText(warning, 240)).filter(Boolean).slice(0, 20)
    : [];

  const startEditing = () => {
    if (!artifact) return;
    setDraft(artifact.preview);
    setBaseRevision(artifact.revision);
    setNotice(null);
    setMode("edit");
  };
  const overLimit = draft.length > MAX_EXTRACTION_CORRECTION_CHARS;
  const unchanged = artifact !== null && draft === artifact.preview;
  const drifted = mode === "edit" && artifact !== null && artifact.revision !== baseRevision;
  const save = () => {
    if (!editor || !artifact || pending || overLimit || drifted) return;
    setPending(true);
    setNotice(null);
    editor.save(draft, baseRevision)
      .then(() => { if (mounted.current) { setMode("view"); setNotice({ kind: "ok", revision: baseRevision + 1 }); } })
      .catch((error: unknown) => {
        if (!mounted.current) return;
        const failure = classifyExtractionUpdateError(error);
        setNotice({ kind: "error", failure: failure.failure, reason: failure.reason });
      })
      .finally(() => { if (mounted.current) setPending(false); });
  };

  const noticeText = (value: Notice): string => {
    if (value.kind === "ok") return t("extractionEdit.saved", { revision: value.revision });
    if (value.failure === "rejected") return t(`extractionEdit.rejected.${value.reason ?? "default"}`);
    return t(`extractionEdit.errors.${value.failure}`);
  };

  return (
    <section className="attachment-extraction card" aria-label={t("extractionLabel")}>
      <header className="attachment-extraction__header">
        <div className="attachment-extraction__heading">
          <h3 className="h1">{name || safeText(extraction.display_name, 120) || t("extractionTitle")}</h3>
          {status ? <Pill tone={status === "failed" ? "bad" : status === "extracted" ? "ok" : "mut"}>{KNOWN_STATUSES.has(status) ? t(`status.${status}`) : status}</Pill> : null}
          {artifact?.corrected_at ? <Pill tone="mut">{t("extractionEdit.correctedPill")}</Pill> : null}
        </div>
        {extraction.degraded === true ? <p className="meta">{safeText(extraction.degraded_reason, 240) || t("degraded")}</p> : null}
        {artifact ? <p className="meta">{t("extractionEdit.revision", { revision: artifact.revision })}</p> : null}
      </header>
      {mode === "edit" && artifact ? (
        <div className="attachment-extraction__editor">
          <textarea
            ref={textareaRef}
            className="field attachment-extraction__textarea"
            aria-label={t("extractionEdit.editorLabel")}
            aria-describedby={`${hintId} ${counterId}`}
            aria-invalid={overLimit || undefined}
            spellCheck={false}
            rows={12}
            value={draft}
            disabled={pending}
            onChange={(event) => { setDraft(event.currentTarget.value); setNotice(null); }}
          />
          <p id={hintId} className="meta">{t("extractionEdit.hint")}</p>
          <p id={counterId} className={`meta${overLimit ? " bad" : ""}`}>{t("extractionEdit.counter", { count: draft.length, max: MAX_EXTRACTION_CORRECTION_CHARS })}</p>
          {drifted ? (
            <div role="alert" className="attachment-extraction__notice">
              <p>{t("extractionEdit.drift", { revision: artifact.revision })}</p>
              <Button size="sm" onPress={() => setBaseRevision(artifact.revision)}>{t("extractionEdit.rebase")}</Button>
            </div>
          ) : null}
          <div className="attachment-extraction__actions">
            <Button variant="primary" size="sm" isDisabled={pending || overLimit || unchanged || drifted} onPress={save}>
              {pending ? t("extractionEdit.saving") : t("extractionEdit.save")}
            </Button>
            <Button size="sm" isDisabled={pending} onPress={() => { setMode("view"); setNotice(null); }}>{t("extractionEdit.cancel")}</Button>
          </div>
        </div>
      ) : (
        <>
          {text ? <pre className="attachment-extraction__text">{text}</pre> : <p className="meta">{t("noText")}</p>}
          {artifact && artifact.preview.length > VIEW_TEXT_LIMIT ? (
            <p className="meta">{t("extractionEdit.truncatedView", { shown: VIEW_TEXT_LIMIT, total: artifact.preview.length })}</p>
          ) : null}
        </>
      )}
      {warnings.length ? <ul className="attachment-extraction__warnings" aria-label={t("warnings")}>{warnings.map((warning, index) => <li key={`${index}-${warning}`}>{warning}</li>)}</ul> : null}
      {/* Region viva: el resultado de guardar se anuncia sin mover el foco. */}
      <div role="status" aria-live="polite" className={notice?.kind === "error" ? "attachment-extraction__notice error" : "attachment-extraction__notice"}>
        {notice ? noticeText(notice) : ""}
      </div>
      {notice?.kind === "error" && notice.failure === "conflict" && editor?.reload ? (
        <Button size="sm" onPress={() => editor.reload?.()}>{t("extractionEdit.reload")}</Button>
      ) : null}
      {canEdit && mode === "view" ? (
        <div className="attachment-extraction__actions">
          <Button ref={editButtonRef} size="sm" onPress={startEditing}>{t("extractionEdit.edit")}</Button>
        </div>
      ) : null}
    </section>
  );
}
