import { describe, expect, it } from "vitest";
import {
  formatTimestamp,
  logTone,
  previewPayload,
  selectExecutions,
  selectSessionActivities,
  selectSessionLogs,
  sessionMetrics,
  type ObservabilitySource,
} from "./observability";

const state = {
  conversationOrder: ["a", "b", "c"],
  conversationsById: {
    a: { summary: { conversation_id: "a", title: "A", archived_at: null, runtime_status: "running", updated_at: "2026-10-01T10:00:00Z", model_target_id: "local" }, model: null, models: [], pendingApproval: null, activities: [{ id: "act", kind: "tool", payload: {}, createdAt: 20 }] },
    b: { summary: { conversation_id: "b", title: "B", archived_at: null, runtime_status: "queued", updated_at: "", model_target_id: "cloud" }, model: null, models: [], pendingApproval: { id: "approval" }, activities: [{ id: "act2", kind: "message", payload: {}, createdAt: 10 }] },
    c: { summary: { conversation_id: "c", title: "", archived_at: null, runtime_status: "idle", updated_at: "", model_target_id: "auto" }, model: null, models: [], pendingApproval: null, activities: [] },
  },
  models: [{ target_id: "local", scope: "local" }, { target_id: "cloud", scope: "cloud" }],
  logs: [{ id: "log1", level: "info", message: "first" }, { id: "log2", level: "warn", message: "second" }],
} as unknown as ObservabilitySource;

describe("observability selectors", () => {
  it("derives only current catalog, approval, activity, and log data", () => {
    expect(sessionMetrics(state)).toEqual({ active: 1, queued: 1, approvals: 1, activities: 2, local: 1, cloud: 1, unknown: 1 });
    expect(selectExecutions(state).map((item) => item.destination)).toEqual(["local", "cloud", "unknown"]);
    expect(selectExecutions(state)[2].title).toBe("c");
    const activities = selectSessionActivities(state);
    expect(activities.map((item) => item.id)).toEqual(["act", "act2"]);
    expect(activities[0]).toMatchObject({ conversationId: "a", conversationTitle: "A", payload: {} });
    expect(selectSessionLogs(state).map((item) => item.id)).toEqual(["log2", "log1"]);
  });

  it("an empty store yields zeros, never invented numbers", () => {
    const empty = { conversationOrder: [], conversationsById: {}, models: [], logs: [] } as unknown as ObservabilitySource;
    expect(sessionMetrics(empty)).toEqual({ active: 0, queued: 0, approvals: 0, activities: 0, local: 0, cloud: 0, unknown: 0 });
    expect(selectExecutions(empty)).toEqual([]);
    expect(selectSessionActivities(empty)).toEqual([]);
    expect(selectSessionLogs(empty)).toEqual([]);
  });

  it("does not count archived conversations", () => {
    const archived = { ...state, conversationsById: { ...state.conversationsById,
      b: { ...state.conversationsById.b, summary: { ...state.conversationsById.b.summary, archived_at: "now" } } } } as ObservabilitySource;
    expect(selectExecutions(archived).map((item) => item.id)).toEqual(["a", "c"]);
    expect(sessionMetrics(archived)).toMatchObject({ queued: 0, approvals: 0, activities: 1 });
  });

  it("ignores a stale conversation model that no longer matches the summary target", () => {
    const stale = { ...state, conversationsById: { ...state.conversationsById,
      c: { ...state.conversationsById.c, model: { target_id: "cloud", scope: "cloud" } } } } as unknown as ObservabilitySource;
    expect(selectExecutions(stale)[2].destination).toBe("unknown");
  });

  it("truncates huge payload previews and maps log levels to tones", () => {
    const preview = previewPayload({ text: "x".repeat(5000) });
    expect(preview.length).toBe(240);
    expect(preview.endsWith("…")).toBe(true);
    expect(logTone("ERROR")).toBe("bad");
    expect(logTone("warning")).toBe("warn");
    expect(logTone("info")).toBe("mut");
  });

  it("keeps unparseable timestamps verbatim", () => {
    expect(formatTimestamp("not-a-date", "es-ES")).toBe("not-a-date");
  });
});
