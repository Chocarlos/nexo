import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { getBridge } from "../bridge";
import { useNexoStore } from "../store";
import "./execution.css";
import { IsolationSection } from "./IsolationSection";
import { TurnModeSection } from "./TurnModeSection";

const ENVIRONMENT_KEYS = [
  "NEXO_RISK_PROFILE", "NEXO_MODEL_PRIVACY_MODE", "NEXO_ALLOW_CLOUD_FALLBACK",
  "NEXO_ASK_BEFORE_CLOUD", "NEXO_GRAPH_ENABLED", "NEXO_GRAPH_BACKEND",
  "NEXO_GRAPH_MAX_NODES", "NEXO_GRAPH_IMPACT_RISK_THRESHOLD",
  "NEXO_GRAPH_IMPACT_CRITICAL_DEPENDENTS", "NEXO_GRAPHRAG_ENABLED",
  "NEXO_GRAPHRAG_SUMMARIZE_IN_DREAM", "NEXO_GRAPH_SUBGRAPH_EXPORT_CAP",
] as const;

// Referencia estable: un `[]` nuevo en cada lectura del selector fuerza renders extra en zustand.
const NO_ACTIVITIES: readonly never[] = [];

export function ExecutionSection() {
  const { t } = useTranslation("execution");
  const parallelism = useNexoStore((state) => state.parallelism);
  // Hasta el handshake `ready` el store guarda un valor por defecto, no el confirmado por el runtime.
  const runtimeReady = useNexoStore((state) => state.protocolOk === true);
  const conversationId = useNexoStore((state) => state.activeConversationId);
  const activities = useNexoStore((state) => conversationId ? state.conversationsById[conversationId]?.activities ?? NO_ACTIVITIES : NO_ACTIVITIES);
  const latestRoots = useMemo(() => [...activities].reverse().find((item) => item.kind === "tool.result:list_roots"), [activities]);
  const result = latestRoots?.payload;
  const artifacts = result?.artifacts && typeof result.artifacts === "object" && !Array.isArray(result.artifacts)
    ? result.artifacts as Record<string, unknown> : {};
  const roots = Array.isArray(artifacts.roots) ? artifacts.roots : null;

  return (
    <section className="settings-sec exec-settings" aria-label={t("title")}>
      <TurnModeSection />
      <IsolationSection />
      <section className="card" aria-labelledby="execution-parallelism">
        <div className="set">
          <div className="txt"><b id="execution-parallelism">{t("parallelism")}</b><span>{t("parallelismHint")}</span></div>
          {runtimeReady ? (
            <div className="seg" role="group" aria-label={t("parallelism")}>
              {[1, 2, 3, 4, 5, 6, 7, 8].map((limit) => (
                <button key={limit} type="button" aria-pressed={parallelism === limit} data-selected={parallelism === limit || undefined}
                  onClick={() => getBridge()?.setParallelism(limit)}>{limit}</button>
              ))}
            </div>
          ) : <span className="meta">{t("parallelismUnavailable")}</span>}
        </div>
      </section>

      <section className="card" aria-labelledby="execution-roots">
        <div className="set">
          <div className="txt"><b id="execution-roots">{t("roots")}</b><span>{t("rootsHint")}</span></div>
          <button className="btn" type="button" disabled={!conversationId || !getBridge()} onClick={() => {
            if (conversationId) getBridge()?.runTool(conversationId, "list_roots", {});
          }}>{t("refreshRoots")}</button>
        </div>
        <div className="exec-roots" aria-live="polite">
          {!conversationId ? <p className="meta">{t("noConversation")}</p>
            : !latestRoots ? <p className="meta">{t("rootsNotLoaded")}</p>
              : roots ? roots.length === 0 ? <p className="meta">{t("noRoots")}</p> : (
                <ul>{roots.map((item, index) => {
                  const root = item && typeof item === "object" ? item as Record<string, unknown> : {};
                  const description = [root.label, root.kind, typeof root.available === "boolean" ? (root.available ? t("available") : t("unavailable")) : null].filter((part) => typeof part === "string").join(" · ");
                  return <li key={`${description}-${index}`}>{description || t("pathFiltered")}</li>;
                })}</ul>
              ) : <p className="meta">{t("noRootsData")}</p>}
        </div>
      </section>

      <section className="card" aria-labelledby="execution-environment">
        <div className="set"><div className="txt"><b id="execution-environment">{t("environment")}</b><span>{t("environmentHint")}</span></div></div>
        <ul className="exec-env">{ENVIRONMENT_KEYS.map((key) => <li key={key}><code>{key}</code></li>)}</ul>
      </section>
    </section>
  );
}
