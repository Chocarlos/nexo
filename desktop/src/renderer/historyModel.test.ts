import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CORE_EVENT_TYPES, REQUEST_TYPES, type ConversationHistoryPageEvent, type ConversationSummary } from "../shared/protocol";
import { useNexoStore } from "./store";
import { mergeToolResults } from "./components/ChatStream";

const generation = "a".repeat(32);
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", archived_at: null });
function page(start = 51, end = 100, reset = true, id?: string): ConversationHistoryPageEvent {
  return { type: "conversation.history.page", conversation_id: "a", ...(id ? { id } : {}), generation, total: 100, next_before: start > 1 ? `${generation}:${start}` : null, reset, messages: Array.from({ length: end - start + 1 }, (_, index) => ({ id: `${generation}:${start + index}`, role: (start + index) % 2 ? "user" : "assistant", content: `message ${start + index}` })) };
}
const apply = (event: Parameters<ReturnType<typeof useNexoStore.getState>["applyEvent"]>[0]) => useNexoStore.getState().applyEvent(event);
const requestHistory = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  requestHistory.mockReset();
  Object.assign(globalThis, { nexo: { requestHistory } });
  useNexoStore.setState({ conversationsById: {}, conversationOrder: [], conversationTombstones: {}, activeConversationId: null, messages: [], pendingApproval: null, turnInFlight: false, sendPending: false });
  apply({ type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...CORE_EVENT_TYPES] }, features: { history_view: 1 } } });
  apply({ type: "conversation.catalog", conversations: [summary("a"), summary("b")], active_conversation_id: "a" });
});
afterEach(() => { vi.useRealTimers(); delete (globalThis as { nexo?: unknown }).nexo; });

describe("durable paginated history reducer and caller", () => {
  it("restores the phases and renders stored tool output without replay", () => {
    const event = page(99, 100);
    event.messages[1].turn_trace = {
      turn_id: "turn-archived", status: "ok", started_at: 10, ended_at: 20,
      phases: [{ stage: "gather", message: "Lectura", iteration: 1, at: 11 }],
      tools: [{ name: "read_file", status: "ok", output: "resultado", target: "app.py", duration_ms: 2, at: 14 }],
    };
    apply(event);
    const { messages, pendingApproval, turnInFlight } = useNexoStore.getState();
    expect(messages[1]).toMatchObject({ turnId: "turn-archived", phases: event.messages[1].turn_trace?.phases });
    expect(mergeToolResults(messages, [])[2]).toMatchObject({ kind: "tool", entry: { name: "read_file" } });
    expect(turnInFlight).toBe(false);
    expect(pendingApproval).toBeNull();
    expect(requestHistory).not.toHaveBeenCalled();
  });
  it("replaces core context with the product page and requests older messages once", () => {
    apply({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "context only" }] });
    apply(page());
    expect(useNexoStore.getState().messages).toHaveLength(50);
    expect(useNexoStore.getState().messages[0].id).toBe(`history-${generation}:51`);
    useNexoStore.getState().requestOlderHistory();
    useNexoStore.getState().requestOlderHistory();
    expect(requestHistory).toHaveBeenCalledTimes(1);
    const [, cursor, limit, requestId] = requestHistory.mock.calls[0];
    expect(cursor).toBe(`${generation}:51`);
    expect(limit).toBe(50);
    apply(page(1, 50, false, requestId));
    expect(useNexoStore.getState().messages).toHaveLength(100);
    expect(useNexoStore.getState().conversationsById.a.historyPage).toMatchObject({ loaded: 100, total: 100, nextBefore: null, requestId: null });
    expect(useNexoStore.getState().messages[0].id).toBe(`history-${generation}:1`);
    apply(page(1, 50, false, requestId));
    expect(useNexoStore.getState().messages).toHaveLength(100);
  });

  it("ignores stale responses, generations and core refreshes after page hydration", () => {
    apply(page());
    apply(page(1, 50, false, "wrong-request"));
    apply({ ...page(1, 50, false), generation: "b".repeat(32) });
    apply({ type: "conversation.history", conversation_id: "a", messages: [] });
    expect(useNexoStore.getState().messages).toHaveLength(50);
  });

  it.each(["idle", "failed", "awaiting_approval", "interrupted"] as const)("reading history does not alter runtime %s or grants", (status) => {
    apply({ type: "runtime.status", conversation_id: "a", status });
    apply({ type: "turn.start", conversation_id: "a", turn_id: "active" });
    const pending = useNexoStore.getState().conversationsById.a;
    apply(page());
    const after = useNexoStore.getState().conversationsById.a;
    expect(after.activeTurnId).toBe(pending.activeTurnId);
    expect(after.pendingApproval).toBe(pending.pendingApproval);
    expect(after.summary.runtime_status).toBe(pending.summary.runtime_status);
  });

  it("correlated page failure retains turn state and allows retry", () => {
    apply(page());
    useNexoStore.getState().requestOlderHistory();
    const requestId = requestHistory.mock.calls[0][3];
    apply({ type: "turn.start", conversation_id: "a", turn_id: "active" });
    apply({ type: "error", conversation_id: "a", id: requestId, message: "Cursor obsoleto" });
    expect(useNexoStore.getState().turnInFlight).toBe(true);
    expect(useNexoStore.getState().conversationsById.a.historyPage?.error).toBe("Cursor obsoleto");
    expect(useNexoStore.getState().messages.some((message) => message.kind === "error")).toBe(false);
    useNexoStore.getState().requestOlderHistory();
    expect(requestHistory).toHaveBeenCalledTimes(2);
  });

  it("times out a page without discarding messages or stopping the turn", () => {
    apply(page());
    useNexoStore.getState().requestOlderHistory();
    vi.advanceTimersByTime(20_000);
    expect(useNexoStore.getState().messages).toHaveLength(50);
    expect(useNexoStore.getState().conversationsById.a.historyPage).toMatchObject({ requestId: null, error: expect.any(String) });
  });

  it("clear generation removes old messages and invalidates inflight pages", () => {
    apply(page());
    useNexoStore.getState().requestOlderHistory();
    const requestId = requestHistory.mock.calls[0][3];
    apply({ ...page(), generation: "b".repeat(32), messages: [], total: 0, next_before: null });
    apply(page(1, 50, false, requestId));
    expect(useNexoStore.getState().messages).toEqual([]);
    expect(useNexoStore.getState().conversationsById.a.historyPage?.loaded).toBe(0);
  });

  it("keeps paginated state isolated and never revives a deleted conversation", () => {
    apply(page());
    apply({ ...page(), conversation_id: "b", generation: "b".repeat(32), messages: [] });
    expect(useNexoStore.getState().messages).toHaveLength(50);
    apply({ type: "conversation.deleted", conversation_id: "a", deleted_conversation_id: "a" });
    apply(page());
    expect(useNexoStore.getState().conversationsById.a).toBeUndefined();
  });

  it("does not request optional pages without backend capability", () => {
    apply(page());
    useNexoStore.setState({ capabilities: { features: {} } });
    useNexoStore.getState().requestOlderHistory();
    expect(requestHistory).not.toHaveBeenCalled();
  });
});
