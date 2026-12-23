// Fila «pasos del turno» (`.act`, plegable) entre la burbuja del usuario y la
// respuesta. Se construye solo con el historial de eventos `phase` y con tiempos
// medidos en el cliente; no hay tool calls ni capas en el runtime, asi que no se
// pintan. Plegada: resumen de una linea + duracion total. Desplegada: cada fase con
// su mensaje real, iteracion y duracion.
import { memo, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { Ic } from "../shell/Ic";
import type { PhaseEntry } from "../store";
import { buildTurnSteps, durationParts, modelNameFromMessage, summaryStages, turnDuration, type TurnStep } from "./stepsLogic";

const KNOWN_STAGES = new Set(["interpret", "plan", "gather", "execute", "model", "compact", "tool_loop", "validate", "review", "revise", "respond", "adversarial", "pdf", "office"]);

export function stepLabel(t: TFunction, step: Pick<TurnStep, "stage" | "message">): string {
  if (step.stage === "model") {
    const model = modelNameFromMessage(step.message);
    return model ? t("steps.stage.modelWith", { model }) : t("steps.stage.model");
  }
  if (KNOWN_STAGES.has(step.stage)) return t(`steps.stage.${step.stage}`);
  return t("steps.stage.unknown", { stage: step.stage ? step.stage[0].toUpperCase() + step.stage.slice(1) : "—" });
}

export function durationLabel(t: TFunction, ms: number): string {
  const parts = durationParts(ms);
  if (parts.kind === "lessThanSecond") return t("steps.duration.lessThanSecond");
  if (parts.kind === "seconds") return t("steps.duration.seconds", { count: parts.count });
  return t("steps.duration.minutes", { minutes: parts.minutes, seconds: parts.seconds });
}

export interface TurnStepsProps {
  readonly phases: readonly PhaseEntry[];
  readonly startedAt: number;
  readonly endedAt: number | null;
}

export const TurnSteps = memo(function TurnSteps({ phases, startedAt, endedAt }: TurnStepsProps) {
  const { t } = useTranslation("chat");
  const [open, setOpen] = useState(false);
  const listId = useId().replace(/:/g, "-");
  const steps = useMemo(() => buildTurnSteps(phases, endedAt), [phases, endedAt]);
  if (steps.length === 0) return null;
  const summary = summaryStages(steps).map((step) => stepLabel(t, step)).join(" · ");
  const total = turnDuration(startedAt, endedAt);

  return (
    <div className="cv-steps-wrap">
      <button
        type="button"
        className="act cv-act"
        aria-expanded={open}
        aria-controls={listId}
        aria-label={t("steps.toggle", { summary })}
        onClick={() => setOpen((value) => !value)}
      >
        <Ic name="activity" style={{ color: "var(--acc)" }} />
        <span className="ttl cv-act-label">{summary}</span>
        {total !== null ? <span className="meta">{durationLabel(t, total)}</span> : null}
        <Ic name={open ? "chevD" : "chevR"} size="s" />
      </button>
      <ol id={listId} className="cv-steps rise" aria-label={t("steps.list")} hidden={!open}>
        {open
          ? steps.map((step) => {
              const label = stepLabel(t, step);
              const message = step.message.trim();
              return (
                <li key={step.key} className="cv-step">
                  <span className="cv-step-dot" aria-hidden="true" />
                  <span className="cv-step-main">
                    <span className="cv-step-label">{label}</span>
                    {message ? <span className="meta cv-step-msg">{message}</span> : null}
                  </span>
                  {step.iteration > 1 ? <span className="meta">{t("steps.iteration", { count: step.iteration })}</span> : null}
                  {step.durationMs !== null ? <span className="meta mono">{durationLabel(t, step.durationMs)}</span> : null}
                </li>
              );
            })
          : null}
      </ol>
    </div>
  );
});
