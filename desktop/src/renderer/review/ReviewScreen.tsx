// Pantalla «Revisión y worktrees».
//
// Presentacional: pinta el `ReviewSnapshot` que entrega el bridge (`review.get`, feature `review`):
// estado git del proyecto, worktrees enlazados a su misión, conflictos de locks entre misiones y los
// puntos de restauración observados por esta conversación. Sin snapshot muestra por qué no hay datos
// (`unavailable`), nunca listas inventadas. Restaurar no vive aquí: el llamador entrega `renderRestore`
// (en producción, `TurnChanges` sobre `tool.run restore_patch`, que exige la aprobación del runtime).
import { useId, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { ReviewRestorePoint, ReviewSnapshot, ReviewWorktree } from "../../shared/protocol";
import { ChangesPanel } from "../diff/ChangesPanel";
import { Button, Pill, type PillTone } from "../ui";
import "./review.css";

export type ReviewUnavailable = "disconnected" | "no-conversation" | "unsupported";

export interface ReviewScreenProps {
  review?: ReviewSnapshot | null;
  unavailable?: ReviewUnavailable | null;
  loading?: boolean;
  error?: string | null;
  onRefresh?: () => void;
  /** Controles de restauración de un punto (con su aprobación). Sin él solo hay vista previa del diff. */
  renderRestore?: (point: ReviewRestorePoint) => ReactNode;
  /** Inicia el borrado gobernado de un worktree que el runtime marca como `removable`. */
  onRemoveWorktree?: (row: ReviewWorktree) => void;
  /** Resultado de la última acción (borrado), anunciado como estado. */
  notice?: string | null;
  focusedPatchId?: string | null;
}

const JOB_TONES: Record<string, PillTone> = {
  completed: "ok", failed: "bad", cancelled: "mut", queued: "mut",
  blocked: "warn", awaiting_approval: "warn", awaiting_user_decision: "warn",
};

function worktreeLabel(row: ReviewWorktree, t: (key: string) => string): string {
  if (row.bare) return t("bare");
  if (row.detached || !row.branch) return t("detached");
  return row.branch;
}

export function ReviewScreen({ review = null, unavailable = null, loading = false, error = null, onRefresh, renderRestore, onRemoveWorktree, notice = null, focusedPatchId = null }: ReviewScreenProps = {}) {
  const { t } = useTranslation("review");
  const ids = useId();
  const [openPoint, setOpenPoint] = useState<string | null>(focusedPatchId);
  const reason = unavailable ?? (review ? null : "unsupported");
  const git = review?.git ?? null;
  const notProject = review?.reason === "project_not_open";
  const gitMissing = notProject ? t("projectNotOpen") : t("gitUnavailable");
  const points = review?.restore_points ?? [];

  return (
    <section className="review page" aria-labelledby={`${ids}-h1`} aria-busy={loading || undefined}>
      <header className="review-head">
        <div className="review-head-row">
          <h1 className="h1" id={`${ids}-h1`}>{t("title")}</h1>
          {onRefresh && !unavailable ? <Button size="sm" isDisabled={loading} onPress={onRefresh}>{loading ? t("loading") : t("refresh")}</Button> : null}
        </div>
        <p className="meta">{t("subtitle")}</p>
        {review ? <p className="meta mono review-root">{review.project_root}</p> : null}
      </header>

      {notice ? <p className="meta" role="status">{notice}</p> : null}
      {error ? <p className="review-error" role="alert">{t("loadFailed", { detail: error })}</p> : null}
      {reason && !review ? (
        <div className="review-empty" role="status">
          <strong>{loading ? t("loading") : t(`unavailable.${reason}.title`)}</strong>
          {loading ? null : <span>{t(`unavailable.${reason}.body`)}</span>}
        </div>
      ) : null}

      {review ? (
        <>
          <section className="review-sec" aria-labelledby={`${ids}-git`}>
            <h2 className="h2" id={`${ids}-git`}>{t("git")}</h2>
            {git ? (
              <div className="card review-git">
                <p><span className="meta">{t("branch")}</span> <strong className="mono">{git.branch || t("detached")}</strong></p>
                <ul className="review-counts">
                  {(["staged", "unstaged", "untracked"] as const).map((group) => (
                    <li key={group}>
                      <details>
                        <summary>{t(`group.${group}`, { count: git[group].length })}</summary>
                        {git[group].length ? <ul className="mono review-paths">{git[group].map((path) => <li key={path}>{path}</li>)}</ul> : null}
                      </details>
                    </li>
                  ))}
                </ul>
                {git.truncated ? <p className="meta">{t("gitTruncated")}</p> : null}
                {git.staged.length + git.unstaged.length + git.untracked.length === 0 ? <p className="meta">{t("gitClean")}</p> : null}
                {git.commits.length ? (
                  <details>
                    <summary>{t("commits", { count: git.commits.length })}</summary>
                    <ol className="mono review-paths">{git.commits.map((line, index) => <li key={`${index}-${line}`}>{line}</li>)}</ol>
                  </details>
                ) : null}
              </div>
            ) : (
              <div className="review-empty" role="status">
                <strong>{gitMissing}</strong>
                {review.reason && !notProject ? <span className="mono">{review.reason}</span> : null}
              </div>
            )}
          </section>

          <section className="review-sec" aria-labelledby={`${ids}-wt`}>
            <h2 className="h2" id={`${ids}-wt`}>{t("worktrees")}</h2>
            {review.worktrees.length === 0 ? (
              <div className="review-empty" role="status">{git ? t("worktreesEmpty") : gitMissing}</div>
            ) : (
              <div className="card review-table">
                {/* A anchos estrechos la tabla desplaza en horizontal: sin foco ni nombre, el teclado no la alcanza (axe scrollable-region-focusable). */}
                <div className="scroll-x" tabIndex={0} role="region" aria-label={t("worktreesScroll")}>
                  <table className="tbl">
                    <thead>
                      <tr>
                        <th scope="col">{t("colWorktree")}</th>
                        <th scope="col">{t("colBranch")}</th>
                        <th scope="col">{t("colMission")}</th>
                        <th scope="col">{t("colChanges")}</th>
                        <th scope="col">{t("colCleanup")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {review.worktrees.map((row) => (
                        <tr key={row.path}>
                          <td className="mono nw">{row.path}{row.current ? <> <Pill tone="acc">{t("current")}</Pill></> : null}</td>
                          <td className="mono">{worktreeLabel(row, t)}</td>
                          <td>
                            {row.job_id ? (
                              <span className="review-mission">
                                <span>{row.mission}</span>
                                {row.job_status ? <Pill tone={JOB_TONES[row.job_status] ?? "acc"}>{t(`jobStatus.${row.job_status}`, { defaultValue: row.job_status })}</Pill> : null}
                              </span>
                            ) : <span className="meta">{t("noMission")}</span>}
                          </td>
                          <td>{row.changes === null ? <span className="meta">—</span> : row.changes === 0 ? t("clean") : t("changes", { count: row.changes })}</td>
                          <td>
                            {row.cleanup ? (
                              <span className="review-cleanup">
                                <Pill tone={row.cleanup.status === "blocked" ? "bad" : "warn"}>{t(`cleanup.${row.cleanup.status}`, { defaultValue: row.cleanup.status })}</Pill>
                                {row.cleanup.command ? <code className="mono">{row.cleanup.command}</code> : null}
                              </span>
                            ) : <span className="meta">—</span>}
                            {row.removable && onRemoveWorktree ? (
                              <Button size="sm" variant="danger" isDisabled={loading} aria-label={t("removeLabel", { path: row.path })} onPress={() => onRemoveWorktree(row)}>{t("remove")}</Button>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {review.worktrees_truncated ? <p className="meta">{t("worktreesTruncated")}</p> : null}
              </div>
            )}
          </section>

          <section className="review-sec" aria-labelledby={`${ids}-conf`}>
            <h2 className="h2" id={`${ids}-conf`}>{t("conflicts")}</h2>
            {review.conflicts.length === 0 ? (
              <div className="review-empty" role="status">{t("conflictsEmpty")}</div>
            ) : (
              review.conflicts.map((conflict) => (
                <article className="card review-conflict" key={conflict.id} aria-label={conflict.targets.join(", ") || conflict.id}>
                  <div className="review-conflict-head">
                    <Pill tone={conflict.state === "resolved" ? "ok" : "warn"}>{t(`conflictState.${conflict.state}`, { defaultValue: conflict.state })}</Pill>
                    <strong className="mono">{conflict.targets.join(", ")}</strong>
                  </div>
                  <p className="meta">{t("conflictJobs", { blocked: conflict.blocked_job_id, owners: conflict.conflicting_job_ids.join(", ") })}</p>
                  <p className="meta">{t("conflictModes", { requested: conflict.requested_mode, existing: conflict.existing_mode })}{conflict.strategy ? ` · ${conflict.strategy}` : ""}</p>
                  <p className="meta mono">{conflict.created_at}</p>
                </article>
              ))
            )}
          </section>

          <section className="review-sec" aria-labelledby={`${ids}-points`}>
            <h2 className="h2" id={`${ids}-points`}>{t("snapshots")}</h2>
            {points.length === 0 ? (
              <div className="review-empty" role="status">{t("snapshotsEmpty")}</div>
            ) : (
              <ol className="review-timeline">
                {points.map((point) => {
                  const open = openPoint === point.patch_id;
                  const panelId = `${ids}-point-${point.patch_id}`;
                  return (
                    <li key={point.patch_id}>
                      <div className="review-point-head">
                        <strong>{t("pointTitle", { count: point.changed_paths.length, first: point.changed_paths[0] ?? point.patch_id })}</strong>
                        <span className="meta mono">{point.created_at ?? point.patch_id}</span>
                        {point.risk_class ? <Pill>{point.risk_class}</Pill> : null}
                        {point.rollback_available ? null : <Pill tone="mut">{t(point.rollback_status === "rolled_back" ? "restored" : "notRestorable")}</Pill>}
                        <Button size="sm" aria-expanded={open} aria-controls={open ? panelId : undefined} onPress={() => setOpenPoint(open ? null : point.patch_id)}>
                          {open ? t("hidePreview") : t("preview")}
                        </Button>
                      </div>
                      {point.drifted_paths?.length ? <p className="meta">{t("changedSincePatch", { paths: point.drifted_paths.join(", ") })}</p> : null}
                      {open ? (
                        <div className="card review-preview" id={panelId}>
                          {renderRestore ? renderRestore(point) : point.diff?.trim() ? <ChangesPanel diffText={point.diff} title={t("diffTitle")} /> : <p className="meta">{t("diffUnavailable")}</p>}
                        </div>
                      ) : null}
                    </li>
                  );
                })}
              </ol>
            )}
          </section>
        </>
      ) : null}
    </section>
  );
}
