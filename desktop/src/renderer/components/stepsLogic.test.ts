import { describe, expect, it } from "vitest";
import type { PhaseEntry } from "../store";
import { buildTurnSteps, durationParts, formatElapsed, modelNameFromMessage, summaryStages, turnDuration } from "./stepsLogic";

const phase = (stage: string, at: number, message = "", iteration = 1): PhaseEntry => ({ stage, message, iteration, at });

describe("turnSteps", () => {
  it("calcula la duracion de cada fase hasta la siguiente y la ultima hasta el fin del turno", () => {
    const steps = buildTurnSteps([phase("interpret", 1000), phase("gather", 2500), phase("model", 4000)], 9000);
    expect(steps.map((s) => s.durationMs)).toEqual([1500, 1500, 5000]);
  });

  it("deja la ultima duracion en null mientras el turno corre", () => {
    const steps = buildTurnSteps([phase("interpret", 1000), phase("gather", 2500)], null);
    expect(steps.map((s) => s.durationMs)).toEqual([1500, null]);
  });

  it("conserva el mensaje real y la iteracion de cada fase", () => {
    const [step] = buildTurnSteps([phase("revise", 10, "Corrigiendo respuesta…", 3)], 20);
    expect(step).toMatchObject({ stage: "revise", message: "Corrigiendo respuesta…", iteration: 3, durationMs: 10 });
  });

  it("no devuelve duraciones negativas si los relojes se desordenan", () => {
    expect(buildTurnSteps([phase("a", 100), phase("b", 50)], 20).map((s) => s.durationMs)).toEqual([0, 0]);
    expect(turnDuration(100, 50)).toBe(0);
    expect(turnDuration(100, null)).toBeNull();
    expect(turnDuration(100, 4100)).toBe(4000);
  });

  it("extrae el modelo de «Generando respuesta con X…»", () => {
    expect(modelNameFromMessage("Generando respuesta con Qwen3 Coder 30B…")).toBe("Qwen3 Coder 30B");
    expect(modelNameFromMessage("Generando respuesta con qwen-local...")).toBe("qwen-local");
    expect(modelNameFromMessage("Generando respuesta")).toBeNull();
    expect(modelNameFromMessage("")).toBeNull();
  });

  it("funde etapas consecutivas repetidas pero no las separadas por otra", () => {
    const steps = buildTurnSteps([phase("model", 0, "Generando respuesta con A…"), phase("model", 1, "Generando respuesta con A…"), phase("validate", 2), phase("revise", 3), phase("validate", 4)], 5);
    expect(summaryStages(steps).map((s) => s.stage)).toEqual(["model", "validate", "revise", "validate"]);
  });

  it("formatea el contador de espera como m:ss", () => {
    expect(formatElapsed(0)).toBe("0:00");
    expect(formatElapsed(12_900)).toBe("0:12");
    expect(formatElapsed(65_000)).toBe("1:05");
    expect(formatElapsed(-5)).toBe("0:00");
  });

  it("descompone duraciones legibles", () => {
    expect(durationParts(200)).toEqual({ kind: "lessThanSecond" });
    expect(durationParts(4_000)).toEqual({ kind: "seconds", count: 4 });
    expect(durationParts(59_400)).toEqual({ kind: "seconds", count: 59 });
    expect(durationParts(72_000)).toEqual({ kind: "minutes", minutes: 1, seconds: 12 });
  });
});
