// Estado del producto en Diagnóstico (feature `diagnostics_view`): versión, carpeta de datos,
// licencia, aislamiento, API local y versión instalada, más doctor y product-check ejecutados de
// verdad por el runtime con su progreso. Las actualizaciones solo muestran la versión instalada:
// comprobar y aplicar pertenecen al servicio del updater y aquí no se simulan.
import { useTranslation } from "react-i18next";
import type { DiagnosticsCheck, DiagnosticsReport, DiagnosticsView } from "../../shared/protocol";
import { Button, Pill, type PillTone } from "../ui";

export interface DiagnosticsProductProps {
  view: DiagnosticsView | null;
  loading: boolean;
  error: string | null;
  running: "doctor" | "product" | null;
  progress: readonly DiagnosticsCheck[];
  report: DiagnosticsReport | null;
  onRefresh: () => void;
  onRun: (check: "doctor" | "product") => void;
}

const CHECK_TONE: Record<string, PillTone> = { OK: "ok", WARN: "warn", FAIL: "bad", SKIP: "mut" };

function tone(status: string): PillTone {
  return CHECK_TONE[status.toUpperCase()] ?? "mut";
}

function CheckList({ checks }: { checks: readonly DiagnosticsCheck[] }) {
  const { t } = useTranslation("diagnostics");
  return (
    <ul className="card dg-checks">
      {checks.map((check, index) => (
        <li key={`${check.name}-${index}`}>
          <Pill tone={tone(check.status)}>{check.status}</Pill>
          <div className="dg-unavail__text">
            <span className="dg-unavail__title">{check.name}{check.optional ? <span className="meta"> · {t("product.optional")}</span> : null}</span>
            <span className="meta">{check.message}</span>
            {check.detail ? <span className="meta mono dg-check-detail">{check.detail}</span> : null}
          </div>
        </li>
      ))}
    </ul>
  );
}

export function DiagnosticsProduct({ view, loading, error, running, progress, report, onRefresh, onRun }: DiagnosticsProductProps) {
  const { t } = useTranslation("diagnostics");
  return (
    <div className="dg-product" aria-busy={loading || running !== null || undefined}>
      <div className="dg-product-head">
        <p className="dg-sub">{t("product.hint")}</p>
        <Button size="sm" isDisabled={loading} onPress={onRefresh}>{loading ? t("product.loading") : t("product.refresh")}</Button>
      </div>
      {error ? <p className="dg-error" role="alert">{t("product.failed", { detail: error })}</p> : null}
      {view ? (
        <dl className="card dg-facts">
          <div><dt>{t("product.version")}</dt><dd className="mono">{view.nexo_version} · {t("product.protocol", { version: view.protocol_version })}</dd></div>
          <div><dt>{t("product.dataDir")}</dt><dd className="mono">{view.data_dir}</dd></div>
          <div><dt>{t("product.license")}</dt><dd>
            <Pill tone={view.license.degraded_to_free ? "warn" : "ok"}>{view.license.edition}</Pill> {view.license.status}
            {view.license.expires_at ? ` · ${t("product.expires", { date: view.license.expires_at })}` : ""}
            {view.license.degraded_to_free ? ` · ${t("product.degraded")}` : ""}
          </dd></div>
          <div><dt>{t("product.isolation")}</dt><dd>
            <Pill tone={view.isolation.real ? "ok" : "warn"}>{view.isolation.real ? t("product.isolated") : t("product.notIsolated")}</Pill> {view.isolation.kind} · {view.isolation.provider}
            {view.isolation.reason ? <span className="meta"> · {view.isolation.reason}</span> : null}
          </dd></div>
          <div><dt>{t("product.api")}</dt><dd>
            <Pill tone={view.api.listening ? "ok" : "mut"}>{view.api.listening ? t("product.listening") : t("product.notListening")}</Pill> <span className="mono">{view.api.host}:{view.api.port}</span>
          </dd></div>
          <div><dt>{t("product.updates")}</dt><dd>{t("product.installed", { version: view.updates.current_version })} · <span className="meta">{t("product.updatesPending")}</span></dd></div>
        </dl>
      ) : !error ? <p className="meta" role="status">{loading ? t("product.loading") : t("product.unavailable")}</p> : null}
      <div className="dg-product-actions">
        <Button size="sm" variant="primary" isDisabled={running !== null} onPress={() => onRun("doctor")}>{running === "doctor" ? t("product.running") : t("product.runDoctor")}</Button>
        <Button size="sm" isDisabled={running !== null} onPress={() => onRun("product")}>{running === "product" ? t("product.running") : t("product.runProduct")}</Button>
      </div>
      {running !== null ? (
        <section aria-live="polite" aria-label={t("product.progress")}>
          <p className="meta" role="status">{t("product.progressCount", { count: progress.length })}</p>
          {progress.length ? <CheckList checks={progress} /> : null}
        </section>
      ) : null}
      {report && running === null ? (
        <section aria-label={t(`product.report.${report.kind}`)}>
          <p className="dg-report-head"><Pill tone={tone(report.status)}>{report.status}</Pill> {t(`product.report.${report.kind}`)}</p>
          {report.json_path ? <p className="meta mono">{t("product.saved", { path: report.json_path })}</p> : null}
          <CheckList checks={report.checks} />
        </section>
      ) : null}
    </div>
  );
}
