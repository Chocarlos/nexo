import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";

export function TurnRouting({ conversationId }: { conversationId: string }) {
  const { t } = useTranslation("layers");
  const routing = useNexoStore((s) => s.conversationsById[conversationId]?.latestTurnRouting);
  if (!routing) return null;
  return <section className="card ly-routing" aria-label={t("routing.title")}>
    <h4>{t("routing.title")}</h4>
    <dl>
      <dt>{t("routing.requested")}</dt><dd>{routing.requested_model_id === "unknown" ? t("routing.unknown") : routing.requested_model_id}</dd>
      <dt>{t("routing.effective")}</dt><dd>{routing.effective_model_id === "none" ? t("routing.noModel") : routing.effective_model_id}</dd>
      <dt>{t(routing.mode_observed ? "routing.mode" : "routing.configuredMode")}</dt><dd>{t(`execution:responseMode.${routing.effective_mode}`)}{routing.pinned_mode ? ` · ${t("routing.pinned")}` : ""}</dd>
      <dt>{t("routing.calls")}</dt><dd>{routing.call_count}</dd>
      <dt>{t("routing.cloud")}</dt><dd>{t(`routing.cloudStatus.${routing.cloud_status}`)}</dd>
    </dl>
    {routing.fallback_chain.length ? <p className="meta">{t("routing.chain")}: {routing.fallback_chain.join(" → ")}</p> : null}
    {routing.data_sent.length ? <p className="meta">{t("routing.categories")}: {routing.data_sent.map((c) => t(`routing.category.${c}`)).join(", ")}</p> : null}
    {routing.reasons.length ? <ul>{routing.reasons.map((r, index) => <li key={index}>{r}</li>)}</ul> : null}
    {routing.truncated ? <p className="meta">{t("routing.partial")}</p> : null}
  </section>;
}
