// Niveles de esfuerzo de razonamiento que ofrece el compositor (none..xhigh).
import type { EffortLevel } from "./experienceTypes";

export const EFFORT_LEVELS = ["none", "low", "medium", "high", "xhigh"] as const satisfies readonly EffortLevel[];

export function normalizeEffort(value: string): EffortLevel {
  return EFFORT_LEVELS.includes(value as EffortLevel) ? value as EffortLevel : "medium";
}
