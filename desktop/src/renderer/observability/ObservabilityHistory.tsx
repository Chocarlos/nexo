// Historial persistido del proyecto (feature `observability_view`): activity.log, egreso auditado,
// locks de workspace, historial de jobs y uso por modelo. Solo pinta lo que entrega
// `observability.get`; la procedencia persistente o de sesión viene indicada por el backend.
import { useTranslation } from "react-i18next";
import type { ObservabilityView } from "../../shared/protocol";
import { Button, Pill } from "../ui";
import { formatTimestamp, logTone } from "./observability";

export interface ObservabilityHistoryProps {
  view: ObservabilityView | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
}

export function ObservabilityHistory({ view, loading, error, onRefresh }: ObservabilityHistoryProps) {
  const { t, i18n } = useTranslation("observability");
  const locale = i18n.language;
  return (
    <section className="obs-history" aria-labelledby="obs-history-h" aria-busy={loading || undefined}>
      <div className="obs-section-head">
        <h2 className="h2" id="obs-history-h">{t("historyTitle")}</h2>
        <Button size="sm" isDisabled={loading} onPress={onRefresh}>{loading ? t("refreshing") : t("refresh")}</Button>
      </div>
      {view ? <p className="meta mono obs-scope">{t("historyScope", { dir: view.data_dir })}</p> : null}
      {error ? <p className="obs-error" role="alert">{t("historyFailed", { detail: error })}</p> : null}
      {!view && !error ? <p className="obs-empty" role="status">{loading ? t("refreshing") : t("unavailable")}</p> : null}
      {view ? (
        <>
          <section className="obs-kpis" aria-label={t("historyKpis")}>
            <div className="kpi"><span className="obs-cell">{t("missionsTotal")}</span><b>{view.metrics.missions_total}</b></div>
            <div className="kpi"><span className="obs-cell">{t("successRate")}</span><b>{Math.round(view.metrics.success_rate * 100)} %</b></div>
            <div className="kpi"><span className="obs-cell">{t("securityBlocks")}</span><b>{view.metrics.security_blocks}</b></div>
            <div className="kpi"><span className="obs-cell">{t("estimatedTokens")}</span><b>{view.metrics.estimated_tokens.toLocaleString(locale)}</b></div>
          </section>
          <div className="obs-grid">
            <section className="card obs-card" aria-labelledby="obs-runs-h">
              <h3 className="h2" id="obs-runs-h">{t("runsTitle")}</h3>
              {view.runs.length ? (
                <ul className="obs-list" aria-labelledby="obs-runs-h">
                  {view.runs.map((run) => (
                    <li key={run.job_id} className="obs-list-row">
                      <span className="obs-title" title={run.objective}>{run.objective}</span>
                      <Pill tone={run.status === "completed" ? "ok" : run.status === "failed" ? "bad" : run.status === "blocked" || run.status === "awaiting_approval" ? "warn" : "mut"}>{t(`job_${run.status}`, { defaultValue: run.status })}</Pill>
                      <span className="obs-cell mono">{run.model ?? t("modelUnknown")}{run.tokens !== null ? ` · ${t("tokens", { count: run.tokens })}` : ""}</span>
                      <time className="obs-cell" dateTime={run.updated_at}>{formatTimestamp(run.updated_at, locale)}</time>
                    </li>
                  ))}
                </ul>
              ) : <p className="obs-empty">{t("noRuns")}</p>}
            </section>
            <section className="card obs-card" aria-labelledby="obs-models-h">
              <h3 className="h2" id="obs-models-h">{t("modelsTitle")}</h3>
              {view.metrics.models.length ? (
                <ul className="obs-list" aria-labelledby="obs-models-h">
                  {view.metrics.models.map((row) => (
                    <li key={row.model} className="obs-detail"><span className="obs-cell mono">{row.model}</span><b>{t("jobsCount", { count: row.jobs })}</b></li>
                  ))}
                </ul>
              ) : <p className="obs-empty">{t("noModels")}</p>}
            </section>
            <section className="card obs-card" aria-labelledby="obs-alog-h">
              <div className="obs-section-head">
                <h3 className="h2" id="obs-alog-h">{t("activityLog")}</h3>
                {view.activity_log.truncated ? <span className="meta">{t("logTail")}</span> : null}
              </div>
              {view.activity_log.lines.length ? (
                <ul className="obs-list obs-scroll" aria-labelledby="obs-alog-h" tabIndex={0}>
                  {view.activity_log.lines.map((line, index) => (
                    <li key={`${line.at}-${index}`} className="obs-hist-row">
                      <span><Pill tone={logTone(line.level)}>{line.level}</Pill></span>
                      <span className="obs-payload"><span className="mono obs-cell">{line.at}</span> {line.message}</span>
                    </li>
                  ))}
                </ul>
              ) : <p className="obs-empty">{view.activity_log.available ? t("noLogLines") : t("noActivityLog")}</p>}
            </section>
            <section className="card obs-card" aria-labelledby="obs-egress-h">
              <div className="obs-section-head">
                <h3 className="h2" id="obs-egress-h">{t("egress")}</h3>
                <span className="meta">{t(view.provider_egress_scope === "persistent" ? "egressScopePersistent" : "egressScope")}</span>
              </div>
              {view.egress.length ? (
                <ul className="obs-list" aria-labelledby="obs-egress-h">
                  {view.egress.map((row, index) => (
                    <li key={`${row.kind}-${index}`} className="obs-list-row">
                      <Pill tone={row.kind === "provider" ? "warn" : "acc"}>{t(`egress_${row.kind}`)}</Pill>
                      <span className="obs-title mono" title={row.target}>{row.target}</span>
                      <span className="obs-cell">{row.event}{row.detail ? ` · ${row.detail}` : ""}</span>
                      {row.at ? <time className="obs-cell" dateTime={row.at}>{formatTimestamp(row.at, locale)}</time> : <span className="obs-cell">{t("thisSession")}</span>}
                    </li>
                  ))}
                </ul>
              ) : <p className="obs-empty">{t("noEgress")}</p>}
            </section>
            <section className="card obs-card" aria-labelledby="obs-locks-h">
              <h3 className="h2" id="obs-locks-h">{t("locks")}</h3>
              {view.locks.length ? (
                <ul className="obs-list" aria-labelledby="obs-locks-h">
                  {view.locks.map((lock) => (
                    <li key={`${lock.target}-${lock.owner_job_id}`} className="obs-list-row">
                      <span className="obs-title mono" title={lock.target}>{lock.target}</span>
                      <Pill tone={lock.expired ? "warn" : "acc"}>{lock.expired ? t("lockExpired") : t(`lock_${lock.mode}`, { defaultValue: lock.mode })}</Pill>
                      <span className="obs-cell mono">{lock.owner_job_id}</span>
                    </li>
                  ))}
                </ul>
              ) : <p className="obs-empty">{t("noLocks")}</p>}
            </section>
          </div>
        </>
      ) : null}
    </section>
  );
}
