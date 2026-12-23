// Derivados del estado del runtime que usa el armazon. Solo datos reales del bridge.
import type { ConversationSummary, ModelTarget } from "../../shared/protocol";
import type { ConversationState, NexoState } from "../store";

/** Conversaciones con una aprobacion pendiente (fuente de la Bandeja y del contador del riel). */
export function selectPendingApprovals(state: NexoState): ConversationState[] {
  return state.conversationOrder
    .map((id) => state.conversationsById[id])
    .filter((conversation): conversation is ConversationState => conversation !== undefined && conversation.pendingApproval !== null);
}

export function selectPendingApprovalCount(state: NexoState): number {
  let count = 0;
  for (const id of state.conversationOrder) if (state.conversationsById[id]?.pendingApproval) count += 1;
  return count;
}

export function isActiveStatus(status: ConversationSummary["runtime_status"]): boolean {
  return status === "running" || status === "queued" || status === "awaiting_approval";
}

/** Modelo efectivo de la conversacion activa, si el catalogo lo conoce. */
export function selectActiveModel(state: NexoState): ModelTarget | null {
  const id = state.activeConversationId;
  const conversation = id ? state.conversationsById[id] : undefined;
  if (!conversation) return null;
  if (conversation.model) return conversation.model;
  return conversation.models.find((model) => model.target_id === conversation.summary.model_target_id) ?? null;
}

export type DateGroup = "today" | "yesterday" | "week" | "older";

export function dateGroup(iso: string, now: Date = new Date()): DateGroup {
  const time = Date.parse(iso);
  if (!Number.isFinite(time)) return "older";
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86_400_000;
  if (time >= startToday) return "today";
  if (time >= startToday - day) return "yesterday";
  if (time >= startToday - 6 * day) return "week";
  return "older";
}

/** Etiqueta corta de tiempo para la fila: «ahora», «14:20», «lun» o «12 sept». */
export function shortTime(iso: string, locale: string, nowLabel: string, now: Date = new Date()): string {
  const time = Date.parse(iso);
  if (!Number.isFinite(time)) return "";
  if (now.getTime() - time < 60_000 && now.getTime() >= time) return nowLabel;
  const group = dateGroup(iso, now);
  const date = new Date(time);
  if (group === "today") return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  if (group === "yesterday" || group === "week") return date.toLocaleDateString(locale, { weekday: "short" }).replace(".", "");
  return date.toLocaleDateString(locale, { day: "numeric", month: "short" }).replace(".", "");
}

/** Proyectos distintos presentes en el catalogo (para el filtro de la barra lateral). */
export function projectsOf(conversations: ConversationSummary[]): string[] {
  return [...new Set(conversations.map((item) => item.project_id?.trim()).filter((item): item is string => Boolean(item)))].sort((a, b) => a.localeCompare(b));
}

export function basename(path: string): string {
  const parts = path.replace(/[\\/]+$/u, "").split(/[\\/]/u);
  return parts[parts.length - 1] || path;
}
