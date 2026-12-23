// Visor y editor de archivos de la pestaña «Archivos» del panel derecho. Muestra el
// archivo abierto con openFile (enlaces de la conversación) o desde el Grafo, lo edita
// si el extractor es texto y lo guarda con write_file. El guardado puede pedir
// aprobación: se decide aquí mismo y se escribe exactamente lo que enseña «Ver cambios».
// Nunca anuncia «Guardado» sin un tool.result ok del runtime.
import { useMemo, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { DiffView } from "../diff/DiffView";
import { ActivityDots } from "../shell/Ic";
import { useNexoStore, type ActiveFile, type FileSaveErrorKey } from "../store";
import { Button, ConfirmDialog, Icon, IconButton } from "../ui";
import { buildLineDiff } from "./lineDiff";
import "./files.css";

const SAVE_ERROR_KEYS = {
  busy: "fileViewerErrorBusy",
  failed: "fileViewerErrorFailed",
  cancelled: "fileViewerErrorCancelled",
  timeout: "fileViewerErrorTimeout",
} as const satisfies Record<FileSaveErrorKey, string>;

const baseName = (path: string): string => path.split(/[\\/]/).pop() || path;
const dirName = (path: string): string => {
  const at = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  return at > 0 ? path.slice(0, at) : "";
};

export function FileViewer() {
  const { t } = useTranslation("system");
  const file = useNexoStore((s) => s.activeFile);
  const opening = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.fileOpen ?? null : null));
  const openError = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.fileOpenError ?? null : null));

  const status = opening && opening.path !== file?.path ? (
    <p className="fv-note" role="status"><ActivityDots size={14} />{t("fileViewerOpening", { name: baseName(opening.path) })}</p>
  ) : openError ? (
    <p className="fv-note fv-bad" role="alert">{t("fileViewerOpenFailed", { name: baseName(openError.path) })}{openError.detail ? ` ${openError.detail}` : ""}</p>
  ) : null;

  if (!file) {
    return (
      <div className="fv-empty">
        {status}
        {opening ? null : (
          <>
            <span className="fv-empty-ic"><Icon name="file" /></span>
            <p className="fv-empty-t">{t("fileViewerEmptyTitle")}</p>
            <p className="meta">{t("fileViewerEmptyHint")}</p>
          </>
        )}
      </div>
    );
  }
  return <OpenFile key={file.path} file={file} status={status} />;
}

function OpenFile({ file, status }: { file: ActiveFile; status: React.ReactNode }) {
  const { t } = useTranslation("system");
  const update = useNexoStore((s) => s.updateActiveFile);
  const close = useNexoStore((s) => s.closeActiveFile);
  const save = useNexoStore((s) => s.saveActiveFile);
  const revert = useNexoStore((s) => s.revertActiveFile);
  const approveSave = useNexoStore((s) => s.approveActiveFileSave);
  const cancelSave = useNexoStore((s) => s.cancelActiveFileSave);
  const [showChanges, setShowChanges] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const [typed, setTyped] = useState("");

  const approval = file.saveApproval ?? null;
  const locked = file.saving || approval !== null;
  const dirty = file.content !== file.originalContent;
  // Durante la aprobación se enseña lo que se va a escribir de verdad (savingContent).
  const proposed = approval ? file.savingContent ?? file.content : file.content;
  const changes = useMemo(
    () => (showChanges || approval ? buildLineDiff(baseName(file.path), file.originalContent, proposed) : null),
    [showChanges, approval, file.path, file.originalContent, proposed],
  );
  const name = baseName(file.path);
  const dir = dirName(file.path);
  const tokenOk = approval?.token === undefined || typed.trim() === approval.token.trim();

  const state = !file.editable ? t("fileViewerReadonly", { extractor: file.extractor })
    : file.saving ? t("fileViewerSaving")
    : dirty ? t("fileViewerUnsaved")
    : file.saved ? t("fileViewerSavedOk")
    : t("fileViewerClean");
  const error = file.saveError ? `${t(SAVE_ERROR_KEYS[file.saveError.key])}${file.saveError.detail ? ` ${file.saveError.detail}` : ""}` : null;

  const requestClose = () => { if (dirty || locked) setConfirmClose(true); else close(); };
  const onEditorKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "s") {
      event.preventDefault();
      save();
    }
  };

  return (
    <section className="fv" aria-label={t("fileViewerLabel")}>
      <header className="fv-head">
        <span className="fv-ic"><Icon name="file" size="s" /></span>
        <div className="fv-title">
          <span className="fv-name mono" title={file.path}>{name}</span>
          {dir ? <span className="meta fv-dir" title={file.path}><bdi>{dir}</bdi></span> : null}
        </div>
        <IconButton icon="x" size="xs" label={t("fileViewerClose")} tooltip onPress={requestClose} />
      </header>
      {status}
      {file.editable ? (
        <textarea
          className="fv-editor"
          value={file.content}
          onChange={(event) => update(event.target.value)}
          onKeyDown={onEditorKey}
          readOnly={locked}
          spellCheck={false}
          aria-label={t("fileViewerContent", { path: file.path })}
        />
      ) : (
        <pre className="fv-editor fv-ro" tabIndex={0} aria-label={t("fileViewerContent", { path: file.path })}>{file.content}</pre>
      )}
      {changes && (showChanges || approval) && (dirty || approval) ? (
        <div className="fv-changes rise"><DiffView file={changes} maxHeight={240} /></div>
      ) : null}
      {approval ? (
        <div className="fv-appr rise" role="group" aria-label={t("fileViewerApprovalTitle", { name })}>
          <p className="fv-appr-t"><Icon name="shield" size="s" />{t("fileViewerApprovalTitle", { name })}</p>
          <p className="meta">{t("fileViewerApprovalBody")}</p>
          {approval.token !== undefined ? (
            <label className="fv-token">
              <span className="meta">{t("fileViewerTokenLabel", { token: approval.token })}</span>
              <input className="field mono" value={typed} onChange={(event) => setTyped(event.target.value)} autoComplete="off" spellCheck={false} />
            </label>
          ) : null}
          <div className="fv-appr-actions">
            <Button size="sm" variant="ghost" onPress={cancelSave}>{t("fileViewerCancelSave")}</Button>
            <Button size="sm" variant="primary" isDisabled={!tokenOk} onPress={() => approveSave(typed)}>{t("fileViewerApprove")}</Button>
          </div>
        </div>
      ) : null}
      {error ? <p className="fv-note fv-bad" role="alert">{error}</p> : null}
      <footer className="fv-foot">
        <span className="fv-state">
          <span className="meta" role="status">{state}</span>
          {dirty && !approval ? (
            <button type="button" className="link fv-toggle" aria-expanded={showChanges} onClick={() => setShowChanges((open) => !open)}>
              {showChanges ? t("fileViewerHideChanges") : t("fileViewerShowChanges")}
            </button>
          ) : null}
        </span>
        <span className="grow" />
        {dirty && !approval ? <Button size="sm" variant="ghost" isDisabled={locked} onPress={revert}>{t("fileViewerRevert")}</Button> : null}
        {file.editable ? (
          <Button size="sm" variant="primary" isDisabled={!dirty || locked} onPress={save}>
            {file.saving ? t("fileViewerSaving") : t("fileViewerSave")}
          </Button>
        ) : null}
      </footer>
      <ConfirmDialog
        open={confirmClose}
        onOpenChange={setConfirmClose}
        title={t("fileViewerDiscardTitle")}
        confirmLabel={t("fileViewerDiscardConfirm")}
        danger
        onConfirm={() => { setConfirmClose(false); close(); }}
      >
        {t("fileViewerDiscardBody", { name })}
      </ConfirmDialog>
    </section>
  );
}
