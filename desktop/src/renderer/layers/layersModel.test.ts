import { describe, expect, it } from "vitest";
import type { UiApprovalEvent } from "../../shared/protocol";
import { buildLayerViews, layerForStage } from "./layersModel";

const patch: UiApprovalEvent = { type: "approval", conversation_id: "c1", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Aplicar", files: ["a.py", "b.py"] };

describe("layersModel", () => {
  it("maps only the phase stages the runtime really emits", () => {
    expect(layerForStage("interpret")).toBe("turn");
    expect(layerForStage("plan")).toBe("turn");
    expect(layerForStage("gather")).toBe("context");
    expect(layerForStage("model")).toBe("model");
    expect(layerForStage("validate")).toBe("validation");
    expect(layerForStage("revise")).toBe("validation");
    expect(layerForStage("adversarial")).toBe("validation");
    expect(layerForStage("problem_map")).toBe("evidence");
    expect(layerForStage("hypothesis")).toBe("evidence");
    // pdf/office son progreso de extraccion de adjuntos, no fases del turno.
    expect(layerForStage("pdf")).toBeNull();
    expect(layerForStage("office")).toBeNull();
    expect(layerForStage("unknown")).toBeNull();
    expect(layerForStage("toString")).toBeNull();
  });

  it("keeps layers without matching phases empty and accepts a matching future snapshot", () => {
    const views = buildLayerViews([{ stage: "model", message: "", iteration: 0 }], null, {
      conversationId: "c1", turnId: "t1", layers: [{ id: "memory", summary: "snapshot", facts: ["fact"] }],
    });
    expect(views.map((layer) => layer.id)).toEqual(["turn", "context", "model", "prepass", "security", "changes", "validation", "memory", "evidence"]);
    expect(views.find((layer) => layer.id === "model")?.phases).toHaveLength(1);
    expect(views.find((layer) => layer.id === "prepass")?.phases).toEqual([]);
    expect(views.find((layer) => layer.id === "memory")?.snapshot?.summary).toBe("snapshot");
    expect(views.every((layer) => layer.approval === null)).toBe(true);
  });

  it("shows a pending patch in security and changes, other approvals only in security", () => {
    const withPatch = buildLayerViews([], patch);
    expect(withPatch.filter((layer) => layer.approval).map((layer) => layer.id)).toEqual(["security", "changes"]);
    const withAction = buildLayerViews([], { ...patch, kind: "action", files: undefined });
    expect(withAction.filter((layer) => layer.approval).map((layer) => layer.id)).toEqual(["security"]);
  });
});
