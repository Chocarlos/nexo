// Panel «Cambios» del lado derecho de la conversacion: lista de archivos del diff,
// visor del archivo elegido y pie con «Revertir el turno».
//
// TurnChanges conecta los callbacks al snapshot observado y al gate del runtime.
// Este visor reutilizable ofrece acciones solo cuando recibe esos callbacks.
import "./diff.css";
import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { useTranslation } from "react-i18next";
import type { PatchDecision } from "../store";
import { ICON_PATHS } from "../ui/iconPaths";
import { DiffView, type DiffViewProps } from "./DiffView";
import { parseUnifiedDiff, type DiffFile } from "./unifiedDiff";

export interface ChangesPanelProps {
  /** Diff unificado completo (puede contener varios archivos). `null` si el runtime no lo entrego. */
  diffText: string | null;
  /** Archivos que el runtime declara afectados (se usa tal cual si no hay diff). */
  files?: string[];
  /** Titulo del panel; por defecto «Cambios». */
  title?: string;
  /** El contenedor ya pinta el titulo (p. ej. el encabezado del panel lateral): no repetir el h2. */
  hideTitle?: boolean;
  /** Estado de la propuesta mostrada (pendiente, aprobada sin confirmar, rechazada, sin resolver). */
  proposal?: PatchDecision;
  /** Si no llega, el pie muestra una nota en vez del boton. Puede devolver una promesa. */
  onRevertTurn?: () => void | Promise<void>;
  /** Motivo concreto por el que no hay boton (esperando aprobacion, ya revertido, propuesta sin aplicar...). Sin el, se asume que el runtime no expone la reversion. */
  revertNote?: string;
  onRevertFile?: DiffViewProps["onRevertFile"];
  onRevertHunk?: DiffViewProps["onRevertHunk"];
  onStageFile?: DiffViewProps["onStageFile"];
  onStageHunk?: DiffViewProps["onStageHunk"];
  onOpenFile?: DiffViewProps["onOpenFile"];
  className?: string;
}

const MAX_LISTED_IN_DIALOG = 8;

/** Prefijo de las claves i18n del aviso de cada estado de la propuesta. */
const PROPOSAL_KEY = {
  pending: "proposalPending",
  approved: "proposalApproved",
  rejected: "proposalRejected",
  unresolved: "proposalUnresolved",
} as const satisfies Record<PatchDecision, string>;

function Icon({ name, className = "ic s" }: { name: keyof typeof ICON_PATHS; className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error) return error;
  return "—";
}

export function ChangesPanel({
  diffText,
  files,
  title,
  hideTitle = false,
  proposal,
  onRevertTurn,
  revertNote,
  onRevertFile,
  onRevertHunk,
  onStageFile,
  onStageHunk,
  onOpenFile,
  className,
}: ChangesPanelProps) {
  const { t } = useTranslation("diff");
  const headingId = useId();
  const listRef = useRef<HTMLUListElement>(null);
  const parsed = useMemo(() => parseUnifiedDiff(diffText), [diffText]);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [revertError, setRevertError] = useState<string | null>(null);

  const hasDiff = parsed.files.length > 0;
  const declared = useMemo(() => (files ?? []).filter((f) => f.length > 0), [files]);
  const fileCount = hasDiff ? parsed.files.length : declared.length;
  const selected: DiffFile | null = hasDiff ? (parsed.files.find((f) => f.path === selectedPath) ?? parsed.files[0]) : null;
  const dialogFiles = hasDiff ? parsed.files.map((f) => f.path) : declared;
  const hasText = typeof diffText === "string" && diffText.trim().length > 0;

  const onListKeyDown = (event: KeyboardEvent<HTMLUListElement>): void => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp" && event.key !== "Home" && event.key !== "End") return;
    const buttons = Array.from(listRef.current?.querySelectorAll<HTMLButtonElement>("button[data-path]") ?? []);
    if (buttons.length === 0) return;
    const current = buttons.findIndex((b) => b === document.activeElement);
    let next = current < 0 ? 0 : current;
    if (event.key === "ArrowDown") next = Math.min(buttons.length - 1, next + 1);
    else if (event.key === "ArrowUp") next = Math.max(0, next - 1);
    else if (event.key === "Home") next = 0;
    else next = buttons.length - 1;
    event.preventDefault();
    const target = buttons[next];
    target.focus();
    setSelectedPath(target.dataset.path ?? null);
  };

  const confirmRevert = async (): Promise<void> => {
    if (!onRevertTurn || pending) return;
    setPending(true);
    setRevertError(null);
    try {
      await onRevertTurn();
      setConfirmOpen(false);
    } catch (error) {
      setRevertError(errorMessage(error));
    } finally {
      setPending(false);
    }
  };

  const openConfirm = (): void => {
    setRevertError(null);
    setConfirmOpen(true);
  };

  return (
    <section
      className={`cp${className ? ` ${className}` : ""}`}
      aria-labelledby={hideTitle ? undefined : headingId}
      aria-label={hideTitle ? (title ?? t("panel.title")) : undefined}
    >
      <div className="cp-head">
        {hideTitle ? null : (
          <h2 id={headingId} className="h2">
            {title ?? t("panel.title")}
          </h2>
        )}
        <span className="cp-totals">
          {fileCount > 0 ? <span>{t("panel.files", { count: fileCount })}</span> : null}
          {hasDiff ? (
            <>
              <span className="add">+{parsed.additions}</span>
              <span className="del">{"−"}{parsed.deletions}</span>
            </>
          ) : null}
        </span>
      </div>

      {proposal ? (
        <div className={`cp-notice cp-notice-${proposal}`} role="status">
          <strong>{t(`panel.${PROPOSAL_KEY[proposal]}Title`)}</strong>
          <p>{t(`panel.${PROPOSAL_KEY[proposal]}Body`)}</p>
        </div>
      ) : null}

      {hasDiff ? (
        <>
          <ul className="cp-list" ref={listRef} aria-label={t("panel.listLabel")} onKeyDown={onListKeyDown}>
            {parsed.files.map((file, index) => {
              const isSelected = selected === file;
              return (
                <li key={`${file.path}:${index}`}>
                  <button
                    type="button"
                    className={`row${isSelected ? " on" : ""}`}
                    aria-current={isSelected ? "true" : undefined}
                    data-path={file.path}
                    onClick={() => setSelectedPath(file.path)}
                  >
                    <Icon name="file" />
                    <span className="ttl mono" title={file.path}>
                      <bdi>{file.path || "—"}</bdi>
                    </span>
                    <span className="add">+{file.additions}</span>
                    <span className="del">{"−"}{file.deletions}</span>
                    <span className="meta mono">
                      <span aria-hidden="true">{file.status}</span>
                      <span className="sr">{t(`status.${file.status}`)}</span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="cp-view">
            {selected ? (
              <DiffView
                key={`${selected.path}:${parsed.files.indexOf(selected)}`}
                file={selected}
                onRevertFile={onRevertFile}
                onRevertHunk={onRevertHunk}
                onStageFile={onStageFile}
                onStageHunk={onStageHunk}
                onOpenFile={onOpenFile}
              />
            ) : (
              <p className="meta cp-empty">{t("panel.noFileSelected")}</p>
            )}
          </div>
        </>
      ) : declared.length > 0 ? (
        <>
          <ul className="cp-list" aria-label={t("panel.listLabel")}>
            {declared.map((path, index) => (
              <li key={`${path}:${index}`}>
                <div className="row" style={{ cursor: "default" }}>
                  <Icon name="file" />
                  <span className="ttl mono" title={path}>
                    <bdi>{path}</bdi>
                  </span>
                </div>
              </li>
            ))}
          </ul>
          <div className="cp-empty">
            <strong>{t("panel.noDiffTitle")}</strong>
            <p className="meta">{t("panel.noDiffBody")}</p>
          </div>
        </>
      ) : hasText ? (
        <div className="cp-empty" role="status">
          <p className="meta">{t("panel.unparseable")}</p>
        </div>
      ) : (
        <div className="cp-empty">
          <strong>{t("panel.emptyTitle")}</strong>
          <p className="meta">{t("panel.emptyBody")}</p>
        </div>
      )}

      <div className="cp-foot">
        <Icon name="rewind" className="ic" />
        {onRevertTurn ? (
          <>
            <span className="meta">{fileCount > 0 ? t("revert.hint", { count: fileCount }) : ""}</span>
            <button type="button" className="btn sm ghost danger" disabled={fileCount === 0} onClick={openConfirm}>
              {t("revert.action")}
            </button>
          </>
        ) : (
          <span className="meta">{revertNote ?? t("revert.unavailable")}</span>
        )}
      </div>

      {onRevertTurn ? (
        <ModalOverlay
          className="scrim"
          isOpen={confirmOpen}
          onOpenChange={(open) => {
            if (!pending) setConfirmOpen(open);
          }}
          isDismissable={!pending}
          isKeyboardDismissDisabled={pending}
        >
          <Modal>
            <Dialog className="dlg cp-dlg" role="alertdialog">
              <Heading slot="title" level={3}>
                {t("revert.title")}
              </Heading>
              <p>{t("revert.body")}</p>
              <ul aria-label={t("panel.listLabel")}>
                {dialogFiles.slice(0, MAX_LISTED_IN_DIALOG).map((path, index) => (
                  <li key={`${path}:${index}`}>
                    <span className="ttl" title={path}>
                      <bdi>{path}</bdi>
                    </span>
                  </li>
                ))}
                {dialogFiles.length > MAX_LISTED_IN_DIALOG ? (
                  <li className="meta">{t("revert.more", { count: dialogFiles.length - MAX_LISTED_IN_DIALOG })}</li>
                ) : null}
              </ul>
              {revertError ? (
                <p className="cp-err" role="alert">
                  {t("revert.error", { message: revertError })}
                </p>
              ) : null}
              <div className="cp-actions">
                <Button className="btn ghost" autoFocus isDisabled={pending} onPress={() => setConfirmOpen(false)}>
                  {t("revert.cancel")}
                </Button>
                <Button className="btn pri danger" isDisabled={pending} onPress={() => void confirmRevert()}>
                  {pending ? t("revert.working") : t("revert.confirm")}
                </Button>
              </div>
            </Dialog>
          </Modal>
        </ModalOverlay>
      ) : null}
    </section>
  );
}
