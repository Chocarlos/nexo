// Pantalla «Memoria y conocimiento».
//
// Memoria operativa, riesgo por módulo, Auto Dream e índice pintan el `MemorySnapshot` que
// entrega `memory.get` (feature `memory_view`, ver RuntimeMemoryScreen). Sin él dicen «No
// disponible todavía»; con él, una lista vacía es «sin registros», no una carencia del motor.
// NEXO.md sí es real desde antes: se busca con `search_files`,
// se lee con `read_file` y se guarda con `write_file` (las tres por `tool.run`); guardar pide
// confirmación aquí y el runtime puede exigir además su propia aprobación.
import { useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore, type ActivityItem } from "../store";
import { approveInstructions, cancelInstructionsApproval, EMPTY_DOCUMENT, findInstructions, instructionsConversationBusy, retryInstructions, saveInstructions, updateInstructions, useInstructionsStore } from "./instructionsState";
export { isNexoFile, pickNexoFile } from "./instructionsState";
import { Button, ConfirmDialog, Pill } from "../ui";
import type { MemorySnapshot } from "./types";
import "./memory.css";

type Section = "operational" | "risk" | "instructions" | "dream" | "index";
const SECTIONS: readonly Section[] = ["operational", "risk", "instructions", "dream", "index"];
/** Actividades llegadas después del marcador (id de la última actividad al lanzar la petición). */
export function activitiesAfter(list: readonly ActivityItem[], markerId: string | null): readonly ActivityItem[] {
  if (markerId === null) return list;
  const index = list.findIndex((item) => item.id === markerId);
  return index < 0 ? list : list.slice(index + 1);
}

export interface MemoryScreenProps {
  snapshot?: MemorySnapshot;
  loading?: boolean;
  error?: string | null;
  onRefresh?: () => void;
  /** Acciones de la memoria operativa (Dream y olvidar un patron): viven dentro de la pagina, bajo los registros. */
  actions?: ReactNode;
}

export function MemoryScreen({ snapshot, loading = false, error = null, onRefresh, actions }: MemoryScreenProps = {}) {
  const { t } = useTranslation("memory");
  const loaded = snapshot?.loaded === true;
  const activeId = useNexoStore((s) => s.activeConversationId);
  const [section, setSection] = useState<Section>("operational");
  const patterns = useMemo(
    () => ({
      repairs: snapshot?.operational?.repairs ?? [],
      failures: snapshot?.operational?.failures ?? [],
      preferences: snapshot?.operational?.preferences ?? [],
    }),
    [snapshot],
  );
  const label = (id: Section): string => (id === "instructions" ? "NEXO.md" : t(`nav.${id}`));

  return (
    <div className="memory-layout">
      <aside className="subnav memory-side" aria-label={t("navLabel")}>
        <h2 className="subnav-title">{t("title")}</h2>
        <nav aria-label={t("navLabel")}>
          {SECTIONS.map((id) => (
            <button key={id} type="button" className="row" aria-current={section === id ? "page" : undefined} onClick={() => setSection(id)}>
              <span className="ttl">{label(id)}</span>
            </button>
          ))}
        </nav>
        <div className="card memory-index-card">
          <p className="lbl">{t("nav.index")}</p>
          <p className="meta">{snapshot?.index ? t("indexSummary", { files: snapshot.index.fileCount, chunks: snapshot.index.chunkCount }) : t("notAvailable")}</p>
        </div>
      </aside>
      <section className="memory-main" aria-labelledby="memory-heading">
        <div key={section} className="memory-page enter-screen">
          <header className="memory-header">
            <div className="memory-header-row">
              <h1 id="memory-heading" className="h1">{t(`heading.${section}`)}</h1>
              {onRefresh && section !== "instructions" ? <Button size="sm" isDisabled={loading} onPress={onRefresh}>{loading ? t("refreshing") : t("refresh")}</Button> : null}
            </div>
            {error && section !== "instructions" ? <p className="memory-status memory-status-bad" role="alert">{t("loadFailedDetail", { detail: error })}</p> : null}
            {section === "operational" ? <p className="memory-description">{t("description")}</p> : null}
            {section === "risk" ? <p className="memory-description">{t("riskHint")}</p> : null}
          </header>

          {section === "operational" ? (
            <div className="memory-groups">
              {(["repairs", "failures", "preferences"] as const).map((kind) => (
                <section key={kind} className="memory-section" aria-labelledby={`memory-${kind}`}>
                  <h2 id={`memory-${kind}`} className="h2">{t(kind)}</h2>
                  {patterns[kind].length ? (
                    <div className="card">
                      {patterns[kind].map((item, index) => (
                        <article className="memory-pattern" key={`${kind}-${index}`}>
                          <h3>{kind === "preferences" ? t(`preference.${item.title}`, { defaultValue: item.title }) : item.title}</h3>
                          <p className="meta">{item.detail}</p>
                          {typeof item.testsPassed === "boolean" ? <Pill tone={item.testsPassed ? "ok" : "warn"}>{item.testsPassed ? t("testsPassed") : t("testsFailed")}</Pill> : null}
                          {typeof item.confidence === "number" ? (
                            <p className="meta">
                              {t("confidence", { value: Math.round(item.confidence * 100) })}
                              {item.observations ? ` · ${t("observations", { count: item.observations })}` : ""}
                            </p>
                          ) : null}
                        </article>
                      ))}
                    </div>
                  ) : (
                    <div className="memory-empty card" role="status">{snapshot?.operational ? t("noneYet") : t("notAvailable")}</div>
                  )}
                </section>
              ))}
              {actions}
            </div>
          ) : null}

          {section === "risk" ? (
            snapshot?.risk?.length ? (
              <div className="card memory-risk-list">
                {snapshot.risk.map((item) => (
                  <div className="memory-risk" key={item.module}>
                    <span className="mono" title={item.module}>{item.module}</span>
                    <progress max={100} value={item.score} aria-label={t("riskValue", { module: item.module })} />
                    <span className="meta">{item.score}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="memory-empty card" role="status">{loaded ? t("noneYet") : t("notAvailable")}</div>
            )
          ) : null}

          {section === "instructions" ? <InstructionsSection key={activeId ?? "none"} /> : null}

          {section === "dream" ? (
            <div className="card memory-empty" role="status">
              {snapshot?.dream ? (
                <div className="memory-stats">
                  <p>{t("dreamStatus")}: <b>{snapshot.dream.due ? t("dreamDue") : t("dreamIdle")}</b></p>
                  <p>{t("lastDream")}: <b>{snapshot.dream.lastDreamAt ?? t("never")}</b></p>
                  {snapshot.dream.due ? null : typeof snapshot.dream.secondsUntilDue === "number" ? (
                    <p>{t("nextDream")}: <b>{t("inMinutes", { count: Math.ceil(snapshot.dream.secondsUntilDue / 60) })}</b></p>
                  ) : typeof snapshot.dream.turnsUntilDue === "number" ? (
                    <p>{t("nextDream")}: <b>{t("inTurns", { count: snapshot.dream.turnsUntilDue })}</b></p>
                  ) : null}
                </div>
              ) : t("notAvailable")}
            </div>
          ) : null}

          {section === "index" ? (
            <div className="card memory-empty" role="status">
              {snapshot?.index ? (
                <div className="memory-stats">
                  <p>{t("files")}: <b>{snapshot.index.fileCount}</b></p>
                  <p>{t("chunks")}: <b>{snapshot.index.chunkCount}</b></p>
                  <p>{t("semantic")}: <b>{snapshot.index.semanticSearch ? t("enabled") : t("disabled")}</b></p>
                  <p>{t("updated")}: <b>{snapshot.index.updatedAt ?? t("notAvailable")}</b></p>
                  {snapshot.index.truncated ? <p className="meta">{t("indexTruncated")}</p> : null}
                </div>
              ) : loaded ? t("notIndexed") : t("notAvailable")}
            </div>
          ) : null}
        </div>
      </section>
    </div>
  );
}

/** NEXO.md conserva documento y borrador por conversación, independiente del editor global. */
function InstructionsSection() {
  const { t } = useTranslation("memory");
  const activeId = useNexoStore((s) => s.activeConversationId);
  const ready = useNexoStore((s) => s.sidecarState === "ready");
  const conversation = useNexoStore((s) => activeId ? s.conversationsById[activeId] : undefined);
  const document = useInstructionsStore((s) => activeId ? s.documents[activeId] ?? EMPTY_DOCUMENT : EMPTY_DOCUMENT);
  const [editing, setEditing] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [approvalOpen, setApprovalOpen] = useState(false);
  const { file, phase, error, approval } = document;
  const dirty = file !== null && file.content !== file.originalContent;
  const busy = phase === "searching" || phase === "opening" || phase === "saving" || phase === "awaitingApproval";
  const conversationBusy = !!conversation && activeId !== null && instructionsConversationBusy(activeId);
  const canStart = !!activeId && ready && !busy && !conversationBusy;
  const loadMessage = error ? `${t(error.key)}${error.detail ? ` ${error.detail}` : ""}` : null;
  const confirmSave = (): void => { if (activeId && canStart) { setEditing(false); saveInstructions(activeId); } };

  return (
    <section className="card memory-doc" aria-labelledby="memory-heading" aria-busy={busy}>
      <div className="memory-doc-head">
        <p className="meta">{file ? <span className="mono">{file.path}</span> : t("projectInstructionsHint")}</p>
        {file && !editing && file.editable ? (
          <Button size="sm" icon="pencil" isDisabled={!canStart} onPress={() => setEditing(true)}>{t("edit")}</Button>
        ) : null}
      </div>

      {!file ? (
        <div className="memory-empty">
          <p>{activeId ? t("notLoaded") : t("noConversation")}</p>
          {activeId && !error ? (
            <div>
              <Button size="sm" isDisabled={!canStart} onPress={() => findInstructions(activeId)}>
                {phase === "searching" ? t("loading") : phase === "opening" ? t("reading") : t("loadInstructions")}
              </Button>
            </div>
          ) : null}
        </div>
      ) : editing ? (
        <div className="memory-editor">
          <textarea autoFocus aria-label={t("contentLabel")} spellCheck={false} value={file.content} onChange={(event) => { if (activeId) updateInstructions(activeId, event.currentTarget.value); }} />
          <div className="memory-actions">
            <Button size="sm" variant="ghost" onPress={() => { if (activeId) updateInstructions(activeId, file.originalContent); setEditing(false); }}>{t("cancel")}</Button>
            <Button size="sm" variant="primary" isDisabled={!dirty || !canStart} onPress={() => setConfirmOpen(true)}>{t("save")}</Button>
          </div>
        </div>
      ) : (
        <pre className="memory-code" tabIndex={0} aria-label={t("contentLabel")}>{file.content}</pre>
      )}

      {loadMessage ? (
        <div className="memory-status memory-status-bad">
          <p role="alert">{loadMessage}</p>
          {activeId ? (
            <Button size="sm" isDisabled={!canStart} onPress={() => {
              if (document.retry === "save") setConfirmOpen(true);
              else retryInstructions(activeId);
            }}>{t("retry")}</Button>
          ) : null}
        </div>
      ) : null}
      {!error && conversationBusy && !busy ? <p className="memory-status" role="status">{t("operationBusy")}</p> : null}
      {!error && (phase === "saving" || phase === "awaitingApproval" || phase === "saved") ? (
        <p className="memory-status" role="status">
          {phase === "saved" ? <Pill tone="ok">{t("saved")}</Pill> : phase === "saving" ? t("saving") : t("awaitingApproval")}
        </p>
      ) : null}
      {(phase === "awaitingApproval" || phase === "failed") && activeId && approval ? (
        <div className="memory-actions">
          <Button size="sm" variant="ghost" isDisabled={!ready} onPress={() => cancelInstructionsApproval(activeId)}>{t("rejectApproval")}</Button>
          {phase === "awaitingApproval" ? <Button size="sm" isDisabled={!ready || conversation?.summary.runtime_status !== "awaiting_approval"} onPress={() => setApprovalOpen(true)}>{t("reviewApproval")}</Button> : null}
        </div>
      ) : null}
      {file && !file.editable ? <p className="meta">{t("readOnly", { extractor: file.extractor })}</p> : null}

      <ConfirmDialog
        key={`save-${canStart}`}
        open={confirmOpen && file !== null && canStart}
        onOpenChange={setConfirmOpen}
        title={t("confirmTitle")}
        confirmLabel={t("confirmSave")}
        cancelLabel={t("cancel")}
        danger
        onConfirm={confirmSave}
      >
        <p>{t("confirmBody")}</p>
        <div className="memory-compare">
          <div><h3 className="lbl">{t("current")}</h3><pre className="memory-code" tabIndex={0} aria-label={t("current")}>{file?.originalContent ?? ""}</pre></div>
          <div><h3 className="lbl">{t("proposed")}</h3><pre className="memory-code" tabIndex={0} aria-label={t("proposed")}>{file?.content ?? ""}</pre></div>
        </div>
      </ConfirmDialog>
      <ConfirmDialog
        open={approvalOpen && phase === "awaitingApproval" && approval !== null && ready && conversation?.summary.runtime_status === "awaiting_approval"}
        onOpenChange={setApprovalOpen}
        title={t("runtimeConfirmTitle")}
        confirmLabel={t("approveWrite")}
        cancelLabel={t("cancel")}
        confirmText={approval?.token}
        danger
        onConfirm={() => { if (activeId) approveInstructions(activeId); }}
      >
        <p>{t("runtimeConfirmBody")}</p>
        <div className="memory-compare">
          <div><h3 className="lbl">{t("current")}</h3><pre className="memory-code" tabIndex={0} aria-label={t("current")}>{file?.originalContent ?? ""}</pre></div>
          <div><h3 className="lbl">{t("proposed")}</h3><pre className="memory-code" tabIndex={0} aria-label={t("proposed")}>{approval?.content ?? ""}</pre></div>
        </div>
      </ConfirmDialog>
    </section>
  );
}
