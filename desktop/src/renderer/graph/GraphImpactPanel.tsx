import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../ui";
import type { RuntimeGraphImpact } from "./model";

export type GetRuntimeImpact = (path: string, signal: AbortSignal) => Promise<RuntimeGraphImpact>;

/** Backend impact may include files omitted from the bounded visible snapshot. */
export function GraphImpactPanel({ path, getImpact }: { path: string; getImpact: GetRuntimeImpact }) {
  const { t } = useTranslation("graph");
  const [generation, setGeneration] = useState(0);
  const [report, setReport] = useState<RuntimeGraphImpact | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setReport(null); setError(false);
    void getImpact(path, controller.signal).then((result) => {
      if (!controller.signal.aborted) setReport(result);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [path, getImpact, generation]);
  return <section aria-label={t("runtime.impactTitle")}>
    <h3 className="lbl">{t("runtime.impactTitle")}</h3>
    {error ? <><p role="alert" className="meta">{t("runtime.impactFailed")}</p><Button onPress={() => setGeneration((value) => value + 1)}>{t("error.retry")}</Button></> : !report ? <p role="status" className="meta">{t("runtime.impactLoading")}</p> : <>
      {(["dependents", "risk", "tests"] as const).map((field) => <div key={field}>
        <p className="meta">{t(`runtime.impact_${field}`)}: <b>{report[field].count}</b></p>
        {report[field].paths.length < report[field].count ? <p className="meta">{t("runtime.impactLimited", { shown: report[field].paths.length, total: report[field].count })}</p> : null}
        <ul>{report[field].paths.map((item) => <li className="mono meta" key={item}><bdi>{item}</bdi></li>)}</ul>
      </div>)}
      {report.truncated ? <p className="meta">{t("runtime.impactTruncated")}</p> : null}
      <p className="meta">{report.recommendation}</p>
    </>}
  </section>;
}
