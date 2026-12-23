// Inicio: saludo, compositor de entrada, atajos y actividad real (calculada con
// las conversaciones del catalogo; no se inventan metricas que el runtime no da).
import { useEffect, useId, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { Ic, NexoLogo } from "../shell/Ic";
import { isActiveStatus, projectsOf } from "../shell/selectors";
import type { IconName } from "../ui/iconPaths";
import { HomeMissions } from "../mission/HomeMissions";
import { Composer } from "../components/Composer";

const WEEKS = 26;

export function HomeScreen() {
  const { t } = useTranslation("shell");
  const logoId = useId();
  const order = useNexoStore((s) => s.conversationOrder);
  const byId = useNexoStore((s) => s.conversationsById);
  const conversations = useMemo(() => order.map((id) => byId[id]?.summary).filter((item): item is ConversationSummary => item !== undefined), [order, byId]);
  const live = conversations.filter((item) => item.archived_at === null);
  const project = useUiStore((s) => s.projectFilter);
  const hour = new Date().getHours();
  const greeting = hour < 12 ? t("home.greeting.morning") : hour < 20 ? t("home.greeting.afternoon") : t("home.greeting.evening");

  return (
    <div className="home">
      <div className="home-hero">
        <NexoLogo id={logoId} size={44} />
        <p className="meta home-greet">{greeting}</p>
        <h1 className="home-h1">
          {project ? <>{t("home.headlineProject")} <span className="home-proj">{project}</span>?</> : t("home.headline")}
        </h1>
      </div>
      <HomeComposer />
      <div className="home-quick">
        <QuickAction icon="diff" title={t("home.quick.review")} hint={t("home.quick.reviewHint")} prompt={t("home.quickPrompt.review")} />
        <QuickAction icon="file" title={t("home.quick.explain")} hint={t("home.quick.explainHint")} prompt={t("home.quickPrompt.explain")} />
        <QuickAction icon="target" title={t("home.quick.fix")} hint={t("home.quick.fixHint")} prompt={t("home.quickPrompt.fix")} />
      </div>
      <HomeMissions />
      {live.length > 0 ? <Activity conversations={live} /> : null}
    </div>
  );
}

/** Crea una conversacion nueva y le envia el primer mensaje cuando el runtime la activa. */
export function useStartConversation(): (text: string) => void {
  const create = useNexoStore((s) => s.createConversation);
  const setPendingPrompt = useUiStore((s) => s.setPendingPrompt);
  const navigate = useUiStore((s) => s.navigate);
  return (text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    const { conversationOrder, conversationsById } = useNexoStore.getState();
    setPendingPrompt(trimmed, [...new Set([...conversationOrder, ...Object.keys(conversationsById)])]);
    create();
    navigate("conversation");
  };
}

function HomeComposer() {
  const { t } = useTranslation("conversation");
  const navigate = useUiStore((s) => s.navigate);
  const ready = useNexoStore((s) => s.sidecarState === "ready" && s.catalogHydrated);
  const conversation = useNexoStore((s) => s.activeConversationId ? s.conversationsById[s.activeConversationId] : undefined);
  const requested = useRef(false);
  const draftOwner = useRef<string | null>(null);
  const fresh = Boolean(conversation?.historyHydrated && conversation.messages.length === 0 && !conversation.turnInFlight && !conversation.sendPending && conversation.summary.runtime_status === "idle");
  useEffect(() => {
    if (fresh && conversation) { draftOwner.current = conversation.summary.conversation_id; return; }
    if (draftOwner.current && draftOwner.current === conversation?.summary.conversation_id) return;
    if (!ready || requested.current || !conversation || !conversation.historyHydrated) return;
    requested.current = true;
    useNexoStore.getState().createConversation();
  }, [ready, fresh, conversation]);
  // Inicio owns a fresh draft; returning here must never send into an old conversation.
  if (!fresh && draftOwner.current !== conversation?.summary.conversation_id) return <p role="status" className="meta">{t("composer.placeholderBusy")}</p>;
  return <Composer variant="home" onSent={() => navigate("conversation")} />;
}
function QuickAction({ icon, title, hint, prompt }: { icon: IconName; title: string; hint: string; prompt: string }) {
  const start = useStartConversation();
  const ready = useNexoStore((s) => s.sidecarState === "ready");
  return (
    <button type="button" className="quick" disabled={!ready} onClick={() => start(prompt)}>
      <span className="quick-ic"><Ic name={icon} /></span>
      <span className="quick-txt"><span className="quick-t">{title}</span><span className="meta">{hint}</span></span>
    </button>
  );
}

function Activity({ conversations }: { conversations: ConversationSummary[] }) {
  const { t } = useTranslation("shell");
  const cells = useMemo(() => heatmap(conversations), [conversations]);
  const stats = [
    { k: t("home.conversations"), v: conversations.length },
    { k: t("home.activeNow"), v: conversations.filter((item) => isActiveStatus(item.runtime_status)).length },
    { k: t("home.awaiting"), v: conversations.filter((item) => item.runtime_status === "awaiting_approval").length },
    { k: t("home.projects"), v: projectsOf(conversations).length },
  ];
  return (
    <section className="card home-activity" aria-label={t("home.activity")}>
      <h2 className="home-act-h">{t("home.activity")}</h2>
      <div className="home-stats">
        {stats.map((stat) => (
          <div key={stat.k} className="home-stat"><span className="meta">{stat.k}</span><span className="home-stat-v num">{stat.v}</span></div>
        ))}
      </div>
      <div className="home-heat" role="img" aria-label={t("home.heatLabel")}>
        {cells.map((level, index) => <span key={index} data-l={level} />)}
      </div>
      <p className="meta">{t("home.heatNote")}</p>
    </section>
  );
}

/** 7 filas x 26 semanas (orden por columnas como en el board), nivel 0..4 por dia. */
export function heatmap(conversations: ConversationSummary[], now: Date = new Date()): number[] {
  const day = 86_400_000;
  const end = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const start = end - (WEEKS * 7 - 1) * day;
  const counts = new Array<number>(WEEKS * 7).fill(0);
  for (const item of conversations) {
    const time = Date.parse(item.updated_at);
    if (!Number.isFinite(time)) continue;
    const local = new Date(time);
    const dayStart = new Date(local.getFullYear(), local.getMonth(), local.getDate()).getTime();
    const index = Math.round((dayStart - start) / day);
    if (index >= 0 && index < counts.length) counts[index] += 1;
  }
  const max = Math.max(1, ...counts);
  // Reordena de dias consecutivos (columnas = semanas) a filas de la rejilla CSS.
  const out: number[] = [];
  for (let row = 0; row < 7; row += 1) {
    for (let week = 0; week < WEEKS; week += 1) {
      const count = counts[week * 7 + row];
      out.push(count === 0 ? 0 : Math.min(4, Math.max(1, Math.ceil((count / max) * 4))));
    }
  }
  return out;
}
