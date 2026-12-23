import { describe, expect, it } from "vitest";
import { EFFORT_LEVELS, normalizeEffort } from "./effort";

describe("niveles de esfuerzo", () => {
  it("ofrece cinco niveles en orden", () => {
    expect(EFFORT_LEVELS).toEqual(["none", "low", "medium", "high", "xhigh"]);
  });

  it("normaliza valores fuera del contrato a medium", () => {
    expect(normalizeEffort("xhigh")).toBe("xhigh");
    expect(normalizeEffort("fuera-de-rango")).toBe("medium");
  });
});
