import { useTranslation } from "react-i18next";

/** Estimacion de entrada contra el presupuesto real; sin medida no inventa un %. */
export function ContextUsage({ used, limit }: { used?: number | null; limit?: number | null }) {
  const { t } = useTranslation("conversation");
  if (typeof used !== "number" || typeof limit !== "number" || !Number.isSafeInteger(used) || !Number.isSafeInteger(limit) || used < 0 || limit <= 0) return null;
  const percent = Math.min(100, Math.round(100 * used / limit));
  const label = t("composer.contextUsage", { used, limit, percent });
  return <span role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={Math.min(used, limit)} title={label}>
    <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeOpacity="0.2" strokeWidth="2" />
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeWidth="2" pathLength="100" strokeDasharray={`${percent} 100`} transform="rotate(-90 12 12)" />
    </svg>
  </span>;
}
