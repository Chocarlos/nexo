// Pasos de un turno derivados SOLO del historial de eventos `phase` (store:
// AssistantMessage.phases). No hay eventos de tool calls ni de capas: lo que no
// llega no se inventa. Modulo puro, sin React, para poder probarlo aislado.
import type { PhaseEntry } from "../store";

export interface TurnStep {
  readonly key: string;
  readonly stage: string;
  /** Mensaje real del runtime para esta fase (puede ser vacio). */
  readonly message: string;
  readonly iteration: number;
  /** Duracion medida en el cliente; null si la fase sigue en curso. */
  readonly durationMs: number | null;
}

/** Duracion de cada fase: hasta el inicio de la siguiente o, la ultima, hasta el fin del turno. */
export function buildTurnSteps(phases: readonly PhaseEntry[], endedAt: number | null): TurnStep[] {
  return phases.map((phase, index) => {
    const end = index + 1 < phases.length ? phases[index + 1].at : endedAt;
    return {
      key: `${index}:${phase.stage}:${phase.iteration}`,
      stage: phase.stage,
      message: phase.message,
      iteration: phase.iteration,
      durationMs: end === null ? null : Math.max(0, end - phase.at),
    };
  });
}

/** Duracion total del turno medida en el cliente; null mientras corre. */
export function turnDuration(startedAt: number, endedAt: number | null): number | null {
  return endedAt === null ? null : Math.max(0, endedAt - startedAt);
}

const MODEL_MESSAGE = /^Generando respuesta con (.+?)(?:…|\.\.\.)?$/u;

/** Nombre del modelo si el mensaje real de la fase `model` lo trae («Generando respuesta con X…»). */
export function modelNameFromMessage(message: string): string | null {
  const match = MODEL_MESSAGE.exec(message.trim());
  return match && match[1].trim() ? match[1].trim() : null;
}

/** Pasos consecutivos de la misma etapa se funden en uno para el resumen de una linea. */
export function summaryStages(steps: readonly TurnStep[]): TurnStep[] {
  const out: TurnStep[] = [];
  for (const step of steps) {
    const last = out[out.length - 1];
    if (last && last.stage === step.stage && !(step.stage === "model" && last.message !== step.message)) continue;
    out.push(step);
  }
  return out;
}

/** m:ss para el contador de espera. */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${seconds < 10 ? "0" : ""}${seconds}`;
}

/** Partes de una duracion legible: {kind:"lessThanSecond"} | {kind:"seconds",count} | {kind:"minutes",minutes,seconds}. */
export type DurationParts =
  | { readonly kind: "lessThanSecond" }
  | { readonly kind: "seconds"; readonly count: number }
  | { readonly kind: "minutes"; readonly minutes: number; readonly seconds: number };

export function durationParts(ms: number): DurationParts {
  const seconds = Math.round(ms / 1000);
  if (ms < 1000 && seconds < 1) return { kind: "lessThanSecond" };
  if (seconds < 60) return { kind: "seconds", count: Math.max(1, seconds) };
  return { kind: "minutes", minutes: Math.floor(seconds / 60), seconds: seconds % 60 };
}
