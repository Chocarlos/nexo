import { describe, expect, it } from "vitest";
import { JOB_STATUSES, MISSION_PHASES, elapsedMinutes, isTerminal, isWorking, phaseProgress, phaseState, statusTone, useMissionStore, type MissionSnapshot } from "./missionModel";

describe("modelo de mision", () => {
  it("cubre los 11 estados reales de job del runtime con un tono", () => {
    expect(JOB_STATUSES).toHaveLength(11);
    for (const status of JOB_STATUSES) expect(["acc", "ok", "warn", "bad", "mut"]).toContain(statusTone(status));
    expect(statusTone("completed")).toBe("ok");
    expect(statusTone("failed")).toBe("bad");
    expect(statusTone("awaiting_approval")).toBe("warn");
  });

  it("distingue trabajo en curso y estados terminales", () => {
    expect(isWorking("running")).toBe(true);
    expect(isWorking("awaiting_approval")).toBe(false);
    expect(isTerminal("cancelled")).toBe(true);
    expect(isTerminal("blocked")).toBe(false);
  });

  it("calcula el progreso y el estado de cada fase", () => {
    expect(phaseProgress("explore", "running")).toBeCloseTo(0.5 / MISSION_PHASES.length);
    expect(phaseProgress("build", "completed")).toBe(1);
    expect(phaseState("plan", "build", "running")).toBe("done");
    expect(phaseState("build", "build", "running")).toBe("current");
    expect(phaseState("report", "build", "running")).toBe("todo");
  });

  it("mide el tiempo transcurrido sin inventarlo", () => {
    expect(elapsedMinutes("2026-10-07T10:00:00Z", Date.parse("2026-10-07T10:18:30Z"))).toBe(18);
    expect(elapsedMinutes("no es fecha")).toBeNull();
  });

  it("el store empieza vacio y guarda snapshots por conversacion", () => {
    expect(useMissionStore.getState().byConversation).toEqual({});
    const snapshot: MissionSnapshot = { conversationId: "c", goal: "g", status: "running", phase: "build", startedAt: "2026-10-07T10:00:00Z", stepsDone: 1, stepLimit: 10, autoApproveSafe: true, steps: [], tree: [], approvals: { autoApproved: 0, pending: 0 }, cloudSends: 0, worktree: null };
    useMissionStore.getState().upsert(snapshot);
    expect(useMissionStore.getState().byConversation.c).toEqual(snapshot);
    useMissionStore.getState().clear("c");
    expect(useMissionStore.getState().byConversation.c).toBeUndefined();
  });
});
