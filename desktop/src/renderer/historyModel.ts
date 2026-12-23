import type { ConversationHistoryPageEvent, HistoryMessage } from "../shared/protocol";
import type { ChatMessage, ConversationState } from "./store";

export interface HistoryPageState {
  generation: string;
  total: number;
  loaded: number;
  nextBefore: string | null;
  requestId: string | null;
  error: string | null;
}

function restore(message: HistoryMessage): ChatMessage {
  const id = `history-${message.id}`;
  const sequence = Number(message.id.split(":")[1]);
  if (message.role === "user") {
    return { kind: "user", id, text: message.content, attachment_refs: message.attachment_refs ?? [], createdAt: sequence };
  }
  const trace = message.turn_trace;
  const turnId = trace?.turn_id ?? id;
  return {
    kind: "assistant", id, turnId, draftSeq: 0, draftText: "", finalText: message.content,
    status: trace?.status ?? "ok", streaming: false, abandoned: false, phase: null, createdAt: sequence,
    phases: trace?.phases ?? [], startedAt: trace?.started_at ?? sequence, endedAt: trace?.ended_at ?? null,
    outcome: trace?.outcome, recoveryActions: trace?.recovery_actions, reviewPatchId: trace?.patch_id,
    historyTools: trace?.tools.map((tool, index) => ({
      id: `${id}:tool:${index}`, name: tool.name, turnId, createdAt: tool.at,
      result: { status: tool.status, output: tool.output, duration_ms: tool.duration_ms, args: { path: tool.target } },
    })),
  };
}

export function reduceHistoryPage(conversation: ConversationState, event: ConversationHistoryPageEvent): ConversationState {
  const previous = conversation.historyPage;
  if (event.id !== undefined && event.id !== previous?.requestId) return conversation;
  if (!event.reset && previous?.generation !== event.generation) return conversation;
  const attachments = { ...conversation.attachments };
  for (const message of event.messages) for (const ref of message.attachment_refs ?? []) attachments[ref.attachment_id] = ref;
  const restored = event.messages.map(restore);
  const existingIds = new Set(conversation.messages.map((message) => message.id));
  const sameGeneration = previous?.generation === event.generation;
  const liveTail = conversation.turnInFlight || conversation.sendPending
    ? conversation.messages.filter((message) => !message.id.startsWith("history-")) : [];
  const messages = event.reset
    ? [...restored, ...(sameGeneration ? liveTail : [])]
    : [...restored.filter((message) => !existingIds.has(message.id)), ...conversation.messages];
  return {
    ...conversation, attachments, messages, historyHydrated: true,
    historyPage: { generation: event.generation, total: event.total, loaded: event.reset ? restored.length : (previous?.loaded ?? 0) + restored.filter((message) => !existingIds.has(message.id)).length, nextBefore: event.next_before, requestId: null, error: null },
  };
}
