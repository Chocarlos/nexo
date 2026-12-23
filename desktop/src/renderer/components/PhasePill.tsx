// Indicador «pensando» del turno en curso: el motivo de marca de dos nodos mas el
// mensaje REAL de la fase actual (evento `phase`). Si el runtime no trajo mensaje se
// usa la etiqueta amable de la etapa; sin fase todavia, «Pensando». No es una region
// viva: el progreso por token/fase no se anuncia al lector de pantalla.
import { useTranslation } from "react-i18next";
import { ActivityDots } from "../shell/Ic";
import type { PhaseInfo } from "../store";
import { normalizeEffort } from "./effort";

const KNOWN_STAGES = new Set(["interpret", "plan", "gather", "execute", "model", "compact", "tool_loop", "validate", "review", "revise", "respond", "adversarial", "pdf", "office"]);

export function PhasePill({ phase, effort = null }: { phase: PhaseInfo | null; effort?: string | null }) {
  const { t } = useTranslation("chat");
  const { t: tc } = useTranslation("conversation");
  const level = effort ? normalizeEffort(effort) : null;
  const label = phase
    ? phase.message.trim() || (KNOWN_STAGES.has(phase.stage) ? t(`steps.live.${phase.stage}`) : t("steps.live.unknown", { stage: phase.stage }))
    : `${t("thinking")}…`;
  return (
    <div className="cv-think">
      <ActivityDots size={20} />
      <span className="cv-think-text">{label}</span>
      {phase && phase.iteration > 1 ? <span className="meta mono">#{phase.iteration}</span> : null}
      {level && level !== "none" ? <span className="meta cv-effort" title={tc(`composer.effort.${level}Hint`)}>{t("reasoning", { level: tc(`composer.effort.${level}`) })}</span> : null}
    </div>
  );
}
