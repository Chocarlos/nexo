// La cola persistida usa approval.list/get; cada decisión relee la autoridad original.
import { useCallback, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { UiApprovalEvent } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { Ic } from "../shell/Ic";
import { selectPendingApprovals } from "../shell/selectors";
import type { IconName } from "../ui/iconPaths";
import { radioGroupKeyDown } from "../ui/radioKeys";
import { isInlineApprovalEvent } from "../components/approvalLogic";
import { RuntimeApprovals } from "./RuntimeApprovals";
import { ApprovalTitleLevelContext } from "../components/InlineApproval";

const FILTERS: readonly InboxFilter[] = ["all", "patch", "action", "plan", "cloud", "mcp"];

export type InboxSource = "patch" | "action" | "plan" | "cloud";
export type InboxFilter = "all" | InboxSource | "mcp";

export function sourceOf(kind: UiApprovalEvent["kind"]): InboxSource {
  if (kind === "cloud_fallback" || kind === "provider_egress") return "cloud";
  return kind;
}

const SOURCE_ICON: Record<InboxSource, IconName> = { patch: "diff", action: "terminal", plan: "plan", cloud: "cloud" };
const SOURCE_TONE: Record<InboxSource, { c: string; bg: string }> = {
  patch: { c: "var(--acc)", bg: "var(--accw)" },
  action: { c: "var(--warn)", bg: "var(--warnw)" },
  plan: { c: "var(--ok)", bg: "var(--okw)" },
  cloud: { c: "var(--bad)", bg: "var(--badw)" },
};

export interface InboxItem { conversationId: string; title: string; approval: UiApprovalEvent; source: InboxSource }

export function InboxScreen({ renderApproval }: { renderApproval?: (item: InboxItem) => ReactNode }) {
  const { t } = useTranslation("inbox");
  const activeId = useNexoStore((s) => s.activeConversationId);
  const features = useNexoStore((s) => s.capabilities?.features as Record<string, unknown> | undefined);
  const pending = useNexoStore(selectPendingApprovals);
  const activate = useNexoStore((s) => s.activateConversation);
  const navigate = useUiStore((s) => s.navigate);
  const [filter, setFilter] = useState<InboxFilter>("all");
  const [selected, setSelected] = useState<string | null>(null);
  // La cola persistida (solicitudes de herramientas MCP incluidas) la carga RuntimeApprovals: su tamano se muestra aparte
  // para no anunciar «0 pendientes» mientras hay solicitudes reales, sin sumarlo a las aprobaciones de las conversaciones.
  // Se ata a la conversacion que la informo: sin la cola montada (o con otra conversacion activa) no queda un «+ N» obsoleto.
  const [persisted, setPersisted] = useState<{ conversationId: string; count: number } | null>(null);
  const queueMounted = Boolean(activeId && features?.approvals === 1);
  const persistedCount = queueMounted && persisted?.conversationId === activeId ? persisted.count : 0;
  const reportQueue = useCallback((count: number) => {
    if (activeId) setPersisted((previous) => previous?.conversationId === activeId && previous.count === count ? previous : { conversationId: activeId, count });
  }, [activeId]);

  const items = useMemo<InboxItem[]>(() => pending.flatMap((conversation) => conversation.pendingApproval ? [{
    conversationId: conversation.summary.conversation_id,
    title: conversation.summary.title,
    approval: conversation.pendingApproval,
    source: sourceOf(conversation.pendingApproval.kind),
  }] : []), [pending]);
  const visible = items.filter((item) => filter === "all" || item.source === filter);
  const current = visible.find((item) => item.conversationId === selected) ?? visible[0] ?? null;
  // La tarjeta local es dueña de título, resumen y archivos. Nube y el fallback
  // sin tarjeta conservan su detalle: InlineApproval no representa esos casos.
  const inlineDetail = Boolean(current && renderApproval && isInlineApprovalEvent(current.approval));
  const counts = (source: InboxSource) => items.filter((item) => item.source === source).length;
  const openConversation = (id: string) => { activate(id); navigate("conversation"); };

  return (
    <div className="inbox">
      <aside className="inbox-list" aria-label={t("listLabel")}>
        <div className="inbox-head">
          <h1 className="h2">{t("title")}</h1>
          <span className="meta">{t("pending", { count: items.length })}</span>
          {persistedCount > 0 ? <span className="meta">{t("persisted", { count: persistedCount })}</span> : null}
        </div>
        <div className="inbox-filters">
          <div className="inbox-chips" role="radiogroup" aria-label={t("filter")} onKeyDown={(event) => radioGroupKeyDown(event, FILTERS, filter, setFilter)}>
            {FILTERS.map((value) => (
              <button key={value} type="button" className="chip" role="radio" aria-checked={filter === value} tabIndex={filter === value ? 0 : -1} data-selected={filter === value || undefined} onClick={() => setFilter(value)}>
                {t(`sources.${value}`)}{value !== "all" && value !== "mcp" && counts(value) > 0 ? <span className="cnt"> {counts(value)}</span> : null}
              </button>
            ))}
          </div>
        </div>
        {visible.length === 0 ? (
          <div className="inbox-empty">
            <Ic name="shieldOk" style={{ color: "var(--ok)" }} />
            <p>{filter === "mcp" ? t(features?.approvals === 1 ? "mcpQueue" : "mcpPending") : items.length === 0 ? t(persistedCount > 0 ? "emptyWithQueue" : "empty") : t("emptyFiltered")}</p>
          </div>
        ) : (
          <ul className="inbox-ul">
            {visible.map((item) => {
              const tone = SOURCE_TONE[item.source];
              const on = current?.conversationId === item.conversationId;
              return (
                <li key={item.conversationId}>
                  <button type="button" className={`ai${on ? " on" : ""}`} aria-current={on ? "true" : undefined} onClick={() => setSelected(item.conversationId)}>
                    <span className="ai-ic" style={{ background: tone.bg, color: tone.c }}><Ic name={SOURCE_ICON[item.source]} /></span>
                    <span className="ai-txt">
                      <span className="lbl" style={{ color: tone.c }}>{t(`kinds.${item.approval.kind}`)}</span>
                      <span className="ai-t">{item.approval.summary}</span>
                      <span className="meta ai-from">{item.title}</span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        <p className="meta inbox-note">{t("note")}</p>
      </aside>
      <section className="inbox-detail" aria-label={t("detailLabel")}>
        {activeId && features?.approvals === 1 ? <RuntimeApprovals key={activeId} conversationId={activeId} controls={features.approval_controls === 1} onCount={reportQueue} onOpened={(id) => { activate(id); setSelected(id); }} /> : null}
        {current ? (
          <div key={current.conversationId} className="page inbox-page rise">
            <div className="inbox-meta">
              <span className="meta">{t("from", { title: current.title })}</span>
              <span className="grow" />
              <button type="button" className="btn sm ghost" onClick={() => openConversation(current.conversationId)}>{t("openConversation")}</button>
            </div>
            {!inlineDetail ? <>
              <h2 className="h1 inbox-h">{t(`kinds.${current.approval.kind}`)}</h2>
              <p className="inbox-summary">{current.approval.summary}</p>
              {current.approval.files && current.approval.files.length > 0 ? (
                <ul className="inbox-files">{current.approval.files.map((file) => <li key={file} className="mono">{file}</li>)}</ul>
              ) : null}
            </> : null}
            {renderApproval ? (
              // h1 «Bandeja» en la lista; el detalle cuelga de él (h2), igual que el encabezado sin tarjeta.
              <ApprovalTitleLevelContext.Provider value={2}>{renderApproval(current)}</ApprovalTitleLevelContext.Provider>
            ) : (
              <p className="meta">{t("decideInConversation")}</p>
            )}
          </div>
        ) : null}
      </section>
    </div>
  );
}
