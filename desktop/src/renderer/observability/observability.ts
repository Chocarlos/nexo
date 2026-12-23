// Selectores puros de Observabilidad. Solo derivan datos que el bridge 0.5 ya entrega al
// store en esta sesion del Desktop; no reconstruyen historial ni inventan cifras.
import type { ConversationId, ConversationSummary, RuntimeStatus } from "../../shared/protocol";
import type { ActivityItem, LogLine, NexoState } from "../store";
import type { PillTone } from "../ui";

/** Reservado para contratos futuros; null indica que el bridge no provee esa fuente. */
export interface ObservabilitySnapshot {
  activityLog: readonly ActivityItem[] | null;
  auditedEgress: readonly unknown[] | null;
  locks: readonly unknown[] | null;
}

/** Porcion del store que leen los selectores (evita suscribirse al store entero). */
export type ObservabilitySource = Pick<NexoState, "conversationOrder" | "conversationsById" | "models" | "logs">;

export interface ObservabilityExecution {
  id: ConversationId;
  title: string;
  status: RuntimeStatus;
  destination: "local" | "cloud" | "unknown";
  updatedAt: string;
}

export interface SessionActivity extends ActivityItem {
  conversationId: ConversationId;
  conversationTitle: string;
}

export interface SessionMetrics {
  active: number;
  queued: number;
  approvals: number;
  activities: number;
  local: number;
  cloud: number;
  unknown: number;
}

export function selectExecutions(state: ObservabilitySource): ObservabilityExecution[] {
  return state.conversationOrder.flatMap((id) => {
    const conversation = state.conversationsById[id];
    if (!conversation || conversation.summary.archived_at !== null) return [];
    return [{ id, title: conversation.summary.title || id, status: conversation.summary.runtime_status,
      destination: destinationFor(state, conversation.summary), updatedAt: conversation.summary.updated_at }];
  });
}

/** Destino del modelo elegido si el catalogo lo conoce; si no (p. ej. «auto»), «unknown». */
function destinationFor(state: ObservabilitySource, summary: ConversationSummary): ObservabilityExecution["destination"] {
  const conversation = state.conversationsById[summary.conversation_id];
  const model = (conversation?.model?.target_id === summary.model_target_id ? conversation.model : null)
    ?? conversation?.models.find((item) => item.target_id === summary.model_target_id)
    ?? state.models.find((item) => item.target_id === summary.model_target_id);
  return model ? model.scope : "unknown";
}

export function selectSessionActivities(state: ObservabilitySource): SessionActivity[] {
  return state.conversationOrder.flatMap((id) => {
    const conversation = state.conversationsById[id];
    if (!conversation) return [];
    const conversationTitle = conversation.summary.title || id;
    return conversation.activities.map((activity) => ({ ...activity, conversationId: id, conversationTitle }));
  }).sort((a, b) => b.createdAt - a.createdAt);
}

/** Logs del sidecar, del mas reciente al mas antiguo. */
export function selectSessionLogs(state: ObservabilitySource): LogLine[] {
  return [...state.logs].reverse();
}

export function sessionMetrics(state: ObservabilitySource): SessionMetrics {
  const executions = selectExecutions(state);
  const local = executions.filter(({ destination }) => destination === "local").length;
  const cloud = executions.filter(({ destination }) => destination === "cloud").length;
  return {
    active: executions.filter(({ status }) => status === "running" || status === "awaiting_approval").length,
    queued: executions.filter(({ status }) => status === "queued").length,
    approvals: executions.reduce((count, { id }) => count + Number(Boolean(state.conversationsById[id]?.pendingApproval)), 0),
    activities: executions.reduce((count, { id }) => count + (state.conversationsById[id]?.activities.length ?? 0), 0),
    local,
    cloud,
    unknown: executions.length - local - cloud,
  };
}

export function logTone(level: string): PillTone {
  const normalized = level.toLowerCase();
  if (normalized === "error" || normalized === "critical") return "bad";
  if (normalized === "warn" || normalized === "warning") return "warn";
  return "mut";
}

const PREVIEW_LIMIT = 240;

/** Resumen de una linea del payload; los resultados de herramientas pueden ser enormes. */
export function previewPayload(payload: Record<string, unknown>): string {
  let text: string;
  try {
    text = JSON.stringify(payload) ?? "";
  } catch {
    text = "";
  }
  return text.length > PREVIEW_LIMIT ? `${text.slice(0, PREVIEW_LIMIT - 1)}…` : text;
}

export function formatTimestamp(iso: string, locale: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "short" }).format(date);
}

export function formatClock(epochMs: number, locale: string): string {
  return new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(epochMs));
}
