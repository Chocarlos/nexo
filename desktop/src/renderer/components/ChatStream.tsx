// Transcripcion de la conversacion (direccion visual v1): columna de 700 px centrada,
// virtualizada con alturas dinamicas a partir de ~60 mensajes. Auto-scroll al final
// SOLO si el usuario ya estaba abajo; si subio a leer aparece «Ir al final».
//
// Rendimiento: cada mensaje es un componente memoizado por identidad del objeto del
// store, asi que un token nuevo solo re-renderiza el mensaje en curso. La firma que
// dispara el auto-scroll mira unicamente el ultimo mensaje (O(1), no un reduce sobre
// toda la lista).
//
// Accesibilidad: role="log" con aria-live="off" (no se anuncia cada token) y una region
// de estado aparte que anuncia solo inicio/fin del turno, errores y aprobaciones.
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { UiApprovalEvent } from "../../shared/protocol";
import { Ic } from "../shell/Ic";
import { useNexoStore, type ChatMessage, type ToolResultEntry } from "../store";
import { BrandMark } from "./icons";
import { InlineApproval } from "./InlineApproval";
import { isInlineApprovalEvent } from "./approvalLogic";
import { MessageBubble, type ChatMessageView } from "./MessageBubble";
import { ToolResultRow } from "./ToolResultRow";
import "./chat.css";

/** Por encima de este numero de elementos la transcripcion se virtualiza. */
export const VIRTUALIZE_MESSAGES = 60;
/** Distancia (px) al fondo por debajo de la cual el usuario cuenta como «abajo». */
const STICK_DISTANCE = 80;

const NO_TOOL_RESULTS: readonly ToolResultEntry[] = [];

/** Fila de resultado de herramienta intercalada en la transcripcion. */
export interface ToolStreamItem { readonly kind: "tool"; readonly id: string; readonly entry: ToolResultEntry }
type StreamItem = ChatMessageView | ToolStreamItem;

/**
 * Intercala los resultados de herramienta: tras el turno del asistente con el mismo
 * `turn_id` si el bridge dio correlacion; si no, donde estaba el final de la
 * transcripcion al recibirse (antes del primer mensaje creado despues), para que no
 * salte por debajo de turnos posteriores. Sin resultados devuelve la misma lista
 * (cero coste por token).
 */
export function mergeToolResults(messages: readonly ChatMessageView[], toolResults: readonly ToolResultEntry[]): readonly StreamItem[] {
  const historicalTurns = new Set<string>();
  const turns = new Set<string>();
  for (const message of messages) {
    if (message.kind !== "assistant") continue;
    turns.add(message.turnId);
    if (message.historyTools !== undefined) historicalTurns.add(message.turnId);
  }
  if (toolResults.length === 0 && historicalTurns.size === 0) return messages;
  const byTurn = new Map<string, ToolStreamItem[]>();
  const loose: ToolStreamItem[] = [];
  for (const entry of toolResults) {
    if (entry.turnId && historicalTurns.has(entry.turnId)) continue;
    const item: ToolStreamItem = { kind: "tool", id: `tool:${entry.id}`, entry };
    if (entry.turnId && turns.has(entry.turnId)) byTurn.set(entry.turnId, [...(byTurn.get(entry.turnId) ?? []), item]);
    else loose.push(item);
  }
  const out: StreamItem[] = [];
  let next = 0;
  for (const m of messages) {
    while (next < loose.length && loose[next].entry.createdAt < m.createdAt) out.push(loose[next++]);
    out.push(m);
    if (m.kind === "assistant") {
      for (const entry of m.historyTools ?? []) out.push({ kind: "tool", id: `tool:${entry.id}`, entry });
      const attached = byTurn.get(m.turnId);
      if (attached) out.push(...attached);
    }
  }
  while (next < loose.length) out.push(loose[next++]);
  return out;
}

/** Ultimo turno del asistente fallido o cancelado y el texto del usuario que lo origino. */
export function retryTargetOf(messages: readonly ChatMessageView[]): { readonly id: string; readonly text: string } | null {
  const last = messages[messages.length - 1];
  if (!last || last.kind !== "assistant" || last.streaming) return null;
  const canRetry = last.recoveryActions
    ? last.recoveryActions.includes("retry")
    : last.abandoned || last.status === "error" || last.status === "cancelled";
  if (!canRetry) return null;
  for (let index = messages.length - 2; index >= 0; index -= 1) {
    const candidate = messages[index];
    if (candidate.kind !== "user") continue;
    // Con adjuntos el reenvio no los reconstruye: no se ofrece para no perderlos en silencio.
    const hasAttachments = (candidate.attachment_refs?.length ?? 0) > 0 || (candidate.attachments?.length ?? 0) > 0;
    return candidate.text.trim() && !hasAttachments && !candidate.rejected ? { id: last.id, text: candidate.text } : null;
  }
  return null;
}

export interface ChatStreamProps {
  readonly emptyMode?: "chat" | "mission";
}

export function ChatStream({ emptyMode = "chat" }: ChatStreamProps) {
  const messages = useNexoStore((s) => s.messages);
  const toolResults = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.toolResults : undefined)) ?? NO_TOOL_RESULTS;
  const conversationId = useNexoStore((s) => s.activeConversationId);
  const pending = useNexoStore((s) => s.pendingApproval);
  const history = useNexoStore((s) => s.activeConversationId ? s.conversationsById[s.activeConversationId]?.historyPage : undefined);
  const loadOlder = useNexoStore((s) => s.requestOlderHistory);
  const sendChat = useNexoStore((s) => s.sendChat);
  const busy = useNexoStore((s) => s.turnInFlight || s.sendPending);
  const { t } = useTranslation("chat");
  const inline = pending !== null && isInlineApprovalEvent(pending);
  return (
    <ChatStreamView
      messages={messages}
      toolResults={toolResults}
      conversationId={conversationId ?? undefined}
      tail={inline ? <InlineApproval /> : null}
      emptyMode={emptyMode}
      onRetry={busy ? undefined : (text) => sendChat(text)}
      announcement={announcementFor(messages, inline ? pending : null, t)}
      history={history ? { more: history.nextBefore !== null, loading: history.requestId !== null, error: history.error, total: history.total, loaded: history.loaded, loadOlder } : undefined}
    />
  );
}

export interface ChatStreamViewProps {
  readonly messages: readonly ChatMessageView[];
  /** Resultados de herramienta recibidos (filas plegables intercaladas). */
  readonly toolResults?: readonly ToolResultEntry[];
  readonly conversationId?: string;
  /** Contenido tras el ultimo mensaje (aprobacion en linea pendiente). */
  readonly tail?: ReactNode;
  readonly emptyMode?: "chat" | "mission";
  /** Texto para la region de estado (se anuncia cuando cambia). */
  readonly announcement?: string;
  /** Umbral de virtualizacion (por defecto 60). */
  readonly virtualizeThreshold?: number;
  readonly onOpenAttachment?: (attachmentId: string) => void;
  readonly onRevealAttachment?: (attachmentId: string) => void;
  /** Reenvia el texto del ultimo turno fallido; ausente mientras hay un turno en curso. */
  readonly onRetry?: (text: string) => void;
  readonly history?: { more: boolean; loading: boolean; error: string | null; total: number; loaded: number; loadOlder: () => void };
}

/** Texto anunciado al lector de pantalla; cambia solo en transiciones del turno. */
export function announcementFor(
  messages: readonly (ChatMessage | ChatMessageView)[],
  pending: UiApprovalEvent | null,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  if (pending) return t("announce.approval", { summary: pending.summary });
  const last = messages[messages.length - 1];
  if (!last) return "";
  if (last.kind === "error") return t("announce.error");
  if (last.kind !== "assistant" || last.id.startsWith("history-")) return "";
  if (last.streaming) return last.abandoned ? t("announce.cancelled") : t("announce.working");
  if (last.abandoned) return t("announce.cancelled");
  if (last.status === "ok") return t("announce.done");
  if (last.status === "error") return t("announce.failed");
  if (last.status === "cancelled") return t("announce.cancelled");
  return "";
}

function lastSignature(messages: readonly ChatMessageView[], hasTail: boolean, lastTool = ""): string {
  const last = messages[messages.length - 1];
  if (!last) return `${lastTool}:${hasTail ? "tail" : ""}`;
  if (last.kind !== "assistant") return `${last.id}:${lastTool}:${hasTail ? "tail" : ""}`;
  return `${lastTool}:${last.id}:${last.draftText.length}:${last.finalText?.length ?? -1}:${last.phases.length}:${last.status ?? ""}:${last.streaming ? 1 : 0}:${hasTail ? "tail" : ""}`;
}

export function ChatStreamView({
  messages,
  toolResults = NO_TOOL_RESULTS,
  conversationId,
  tail = null,
  emptyMode = "chat",
  announcement = "",
  virtualizeThreshold = VIRTUALIZE_MESSAGES,
  onOpenAttachment,
  onRevealAttachment,
  onRetry,
  history,
}: ChatStreamViewProps) {
  const { t } = useTranslation("chat");
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null);
  const stick = useRef(true);
  const [atBottom, setAtBottom] = useState(true);
  const prevCount = useRef(0);
  const previousWindow = useRef({ first: "", last: "", height: 0, top: 0 });
  const hasTail = tail !== null && tail !== undefined && tail !== false;
  const items = useMemo(() => mergeToolResults(messages, toolResults), [messages, toolResults]);
  const itemCount = items.length + (hasTail ? 1 : 0);
  // Id del ultimo resultado, no la cuenta: con el tope de 100 la cuenta deja de cambiar.
  const signature = lastSignature(messages, hasTail, toolResults[toolResults.length - 1]?.id ?? "");
  const virtualized = itemCount > virtualizeThreshold;
  const retryTarget = useMemo(() => (onRetry ? retryTargetOf(messages) : null), [onRetry, messages]);

  const pin = useCallback(() => {
    if (scrollEl) scrollEl.scrollTop = scrollEl.scrollHeight;
  }, [scrollEl]);

  // Fijar al fondo al cambiar el ultimo mensaje o al llegar uno nuevo. Un mensaje del
  // propio usuario siempre vuelve a enganchar el scroll.
  useLayoutEffect(() => {
    const previous = previousWindow.current;
    const firstId = messages[0]?.id ?? "";
    const lastId = messages[messages.length - 1]?.id ?? "";
    const prepended = previous.first && previous.first !== firstId && previous.last === lastId;
    if (prepended && scrollEl) {
      stick.current = false;
      scrollEl.scrollTop = previous.top + (scrollEl.scrollHeight - previous.height);
    }
    const grew = itemCount > prevCount.current;
    const last = messages[messages.length - 1];
    if (grew && last && last.kind === "user" && previous.last !== last.id) stick.current = true;
    prevCount.current = itemCount;
    if (stick.current) pin();
    previousWindow.current = { first: firstId, last: lastId, height: scrollEl?.scrollHeight ?? 0, top: scrollEl?.scrollTop ?? 0 };
  }, [itemCount, signature, messages, pin, scrollEl]);

  // El contenido tambien crece sin que cambie el estado (medicion de filas virtuales,
  // imagenes, plegar/desplegar pasos): se observa el alto y se fija si seguimos abajo.
  useEffect(() => {
    if (!contentEl || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (stick.current) pin();
    });
    observer.observe(contentEl);
    return () => observer.disconnect();
  }, [contentEl, pin]);

  const onScroll = () => {
    if (!scrollEl) return;
    const distance = scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight;
    const near = distance < STICK_DISTANCE;
    stick.current = near;
    setAtBottom(near);
    previousWindow.current.height = scrollEl.scrollHeight;
    previousWindow.current.top = scrollEl.scrollTop;
    if (scrollEl.scrollTop < STICK_DISTANCE && history?.more && !history.loading && !history.error) history.loadOlder();
  };

  const toEnd = () => {
    if (!scrollEl) return;
    stick.current = true;
    setAtBottom(true);
    const reduced = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (typeof scrollEl.scrollTo === "function") scrollEl.scrollTo({ top: scrollEl.scrollHeight, behavior: reduced ? "auto" : "smooth" });
    else pin();
  };

  const renderMessage = (item: StreamItem) => item.kind === "tool" ? (
    <ToolResultRow entry={item.entry} />
  ) : (
    <MessageBubble
      message={item}
      conversationId={conversationId}
      onOpenAttachment={onOpenAttachment}
      onRevealAttachment={onRevealAttachment}
      onRetry={retryTarget && onRetry && retryTarget.id === item.id ? () => onRetry(retryTarget.text) : undefined}
    />
  );

  return (
    <div className="chat-v1">
      {history ? <div className="cv-history" role="group" aria-label={t("historyLabel")}>
        <span className="meta">{t("historyCount", { loaded: history.loaded, total: history.total })}</span>
        {history.more ? <button type="button" className="btn sm" disabled={history.loading} onClick={history.loadOlder}>{t(history.loading ? "historyLoading" : "historyOlder")}</button> : null}
        {history.error ? <span role="alert" className="meta">{history.error}</span> : null}
      </div> : null}
      <div
        ref={setScrollEl}
        className="cv-scroll"
        role="log"
        aria-live="off"
        aria-label={t("log")}
        tabIndex={0}
        onScroll={onScroll}
      >
        <div ref={setContentEl} className={`cv-col${virtualized ? " cv-col-virtual" : ""}`}>
          {itemCount === 0 ? <EmptyState mode={emptyMode} /> : null}
          {virtualized ? (
            <VirtualItems scrollEl={scrollEl} messages={items} tail={hasTail ? tail : null} renderMessage={renderMessage} />
          ) : (
            <>
              {items.map((message) => (
                <div className="cv-item" key={message.id}>{renderMessage(message)}</div>
              ))}
              {hasTail ? <div className="cv-item">{tail}</div> : null}
            </>
          )}
        </div>
      </div>
      {!atBottom && itemCount > 0 ? (
        <button type="button" className="btn sm cv-to-end" onClick={toEnd}>
          <Ic name="chevD" size="s" />
          {t("toEnd")}
        </button>
      ) : null}
      <div className="sr" role="status" aria-live="polite" aria-atomic="true">{announcement}</div>
    </div>
  );
}

interface VirtualItemsProps {
  readonly scrollEl: HTMLDivElement | null;
  readonly messages: readonly StreamItem[];
  readonly tail: ReactNode;
  readonly renderMessage: (message: StreamItem) => ReactNode;
}

function VirtualItems({ scrollEl, messages, tail, renderMessage }: VirtualItemsProps) {
  const count = messages.length + (tail ? 1 : 0);
  const virtualizer = useVirtualizer({
    count,
    getScrollElement: () => scrollEl,
    estimateSize: () => 120,
    overscan: 6,
    getItemKey: (index) => (index < messages.length ? messages[index].id : "tail"),
  });
  return (
    <div className="cv-virtual-space" style={{ height: virtualizer.getTotalSize() }}>
      {virtualizer.getVirtualItems().map((item) => (
        <div
          key={item.key}
          ref={virtualizer.measureElement}
          data-index={item.index}
          className="cv-item cv-item-virtual"
          style={{ transform: `translateY(${item.start}px)` }}
        >
          {item.index < messages.length ? renderMessage(messages[item.index]) : tail}
        </div>
      ))}
    </div>
  );
}

const EmptyState = memo(function EmptyState({ mode = "chat" }: { mode?: "chat" | "mission" }) {
  const { t } = useTranslation("chat");
  if (mode === "mission") {
    return (
      <div className="cv-empty cv-empty-mission">
        <p className="meta">{t("empty.mission")}</p>
      </div>
    );
  }
  return (
    <div className="cv-empty">
      <BrandMark width={40} height={40} />
      {/* h2: el h1 de la pagina es el titulo de la conversacion (ConversationScreen). */}
      <h2 className="h2">{t("empty.title")}</h2>
      <p className="meta">{t("empty.body")}</p>
      <p className="meta">{t("empty.hint")}</p>
    </div>
  );
});
