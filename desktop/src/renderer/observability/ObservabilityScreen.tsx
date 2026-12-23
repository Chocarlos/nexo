// Observabilidad (Observabilidad.dc.html) con datos REALES del bridge 0.5: catalogo de
// conversaciones, aprobaciones pendientes, actividades y logs recibidos en ESTA sesion del
// Desktop (memoria del store). El historial persistido del proyecto (activity.log, egreso
// auditado, locks, jobs y uso por modelo) llega por `observability.get` como prop `history`
// (RuntimeObservabilityScreen); sin esa feature se muestra «No disponible todavia».
// Sin datos de demostracion: solo lo que llega del bridge.
import { useMemo, useRef, type ReactNode } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useTranslation } from "react-i18next";
import type { RuntimeStatus } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { Button, Pill, type PillTone } from "../ui";
import { formatSnapshot, splitKeys, SNAPSHOT_LISTS, SNAPSHOT_SCALARS } from "../screens/diagnosticsModel";
import {
  formatClock,
  formatTimestamp,
  logTone,
  previewPayload,
  selectExecutions,
  selectSessionActivities,
  selectSessionLogs,
  sessionMetrics,
  type ObservabilitySource,
} from "./observability";
import { ObservabilityHistory, type ObservabilityHistoryProps } from "./ObservabilityHistory";
import "./observability.css";

const STATUS_TONE: Record<RuntimeStatus, PillTone> = {
  idle: "mut",
  queued: "acc",
  running: "ok",
  awaiting_approval: "warn",
  failed: "bad",
  interrupted: "warn",
};

const GAPS = ["activityLog", "egress", "locks"] as const;

export function ObservabilityScreen({ history }: { history?: ObservabilityHistoryProps } = {}) {
  const { t, i18n } = useTranslation("observability");
  const { t: td } = useTranslation("diagnostics");
  const conversationOrder = useNexoStore((state) => state.conversationOrder);
  const conversationsById = useNexoStore((state) => state.conversationsById);
  const models = useNexoStore((state) => state.models);
  const logs = useNexoStore((state) => state.logs);
  const parallelism = useNexoStore((state) => state.parallelism);
  const statusSnapshot = useNexoStore((state) => state.statusSnapshot);
  const statusView = useMemo(() => splitKeys(statusSnapshot, SNAPSHOT_SCALARS, SNAPSHOT_LISTS), [statusSnapshot]);
  const activeConversationId = useNexoStore((state) => state.activeConversationId);
  const activateConversation = useNexoStore((state) => state.activateConversation);
  const navigate = useUiStore((state) => state.navigate);
  const source: ObservabilitySource = useMemo(
    () => ({ conversationOrder, conversationsById, models, logs }),
    [conversationOrder, conversationsById, models, logs],
  );
  const metrics = useMemo(() => sessionMetrics(source), [source]);
  const executions = useMemo(() => selectExecutions(source), [source]);
  const activities = useMemo(() => selectSessionActivities(source), [source]);
  const sessionLogs = useMemo(() => selectSessionLogs(source), [source]);
  const locale = i18n.language;

  const openConversation = (id: string) => {
    if (conversationsById[id]) {
      activateConversation(id);
      navigate("conversation");
    }
  };

  const exportSession = () => {
    const payload = {
      scope: "current-desktop-session", exportedAt: new Date().toISOString(), metrics,
      executions, activities, logs: sessionLogs, activeConversationStatus: statusSnapshot, parallelism,
      ...(history?.view ? { projectHistory: history.view } : {}),
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "nexo-observability-session.json";
    link.click();
    // Se libera en el siguiente tick para no cortar la descarga en Chromium.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };

  return (
    <section className="obs-page" aria-labelledby="obs-h1">
      <header className="obs-header">
        <div>
          <h1 className="h1" id="obs-h1">{t("title")}</h1>
          <p className="meta">{t("subtitle")}</p>
        </div>
        <Button size="sm" onPress={exportSession}>{t("export")}</Button>
      </header>
      <p className="obs-scope">{t("scope")}</p>
      <section className="obs-kpis" aria-labelledby="obs-kpis-h">
        <h2 className="obs-sr" id="obs-kpis-h">{t("kpisTitle")}</h2>
        <Kpi label={t("active")} value={metrics.active} />
        <Kpi label={t("queued")} value={metrics.queued} />
        <Kpi label={t("approvals")} value={metrics.approvals} />
        <Kpi label={t("activities")} value={metrics.activities} />
      </section>
      <div className="obs-grid">
        <section className="card obs-card" aria-labelledby="obs-exec-h">
          <div className="obs-section-head">
            <h2 className="h2" id="obs-exec-h">{t("executionTitle")}</h2>
            <span className="meta">{t("executionHint")}</span>
          </div>
          <div className="obs-legend">
            <span>{t("local")}: {metrics.local}</span>
            <span>{t("cloud")}: {metrics.cloud}</span>
            <span>{t("unknown")}: {metrics.unknown}</span>
          </div>
          {executions.length ? (
            <div className="obs-exec">
              <div className="obs-table-head" aria-hidden="true">
                <span>{t("conversation")}</span><span>{t("status")}</span><span>{t("mode")}</span><span>{t("updated")}</span>
              </div>
              <VirtualList label={t("executionTitle")} count={executions.length} estimate={48} className="obs-exec-list">
                {(index) => {
                  const item = executions[index];
                  const isSelected = item.id === activeConversationId;
                  return {
                    key: item.id,
                    className: "obs-exec-item",
                    content: (
                      <button
                        type="button"
                        className={`obs-table-row obs-row-btn${isSelected ? " is-active" : ""}`}
                        onClick={() => openConversation(item.id)}
                        aria-current={isSelected ? "true" : undefined}
                      >
                        {/* Nombre accesible = acción + contenido visible (título, estado, destino y fecha). */}
                        <span className="obs-sr">{t("openConversation")}</span>
                        <span className="obs-title" title={item.title}>{item.title}</span>
                        <span className="obs-status-cell"><Pill tone={STATUS_TONE[item.status]}>{t(`status_${item.status}`)}</Pill></span>
                        <span className="obs-cell" title={t(item.destination)}>{t(item.destination)}</span>
                        <span className="obs-cell">{item.updatedAt ? <time dateTime={item.updatedAt}>{formatTimestamp(item.updatedAt, locale)}</time> : "—"}</span>
                      </button>
                    ),
                  };
                }}
              </VirtualList>
            </div>
          ) : <p className="obs-empty">{t("noConversations")}</p>}
        </section>
        <section className="card obs-card" aria-labelledby="obs-status-h">
          <h2 className="h2" id="obs-status-h">{t("statusTitle")}</h2>
          <div className="obs-detail"><span className="obs-cell">{t("parallelism")}</span><b>{parallelism}</b></div>
          {/* Mismas filas y etiquetas que Diagnostico; lo no reconocido queda en «Detalles tecnicos». */}
          {statusView.rows.map((row) => (
            <div key={row.key} className="obs-detail"><span className="obs-cell">{td(`snapshot.${row.key}`)}</span><b>{formatSnapshot(td, row)}</b></div>
          ))}
          {statusView.lists.map((list) => (
            <div key={list.key} className="obs-detail obs-detail-list"><span className="obs-cell">{td(`snapshot.${list.key}`)}</span><span>{list.items.join(", ")}</span></div>
          ))}
          {statusView.unknown.length > 0 ? (
            <details className="obs-tech">
              <summary>{td("technical.snapshot")}</summary>
              <pre className="obs-json" tabIndex={0}>{JSON.stringify(Object.fromEntries(statusView.unknown.map((row) => [row.key, row.value])), null, 2)}</pre>
            </details>
          ) : null}
          {statusView.rows.length + statusView.lists.length + statusView.unknown.length === 0 ? <p className="obs-empty">{t("noStatus")}</p> : null}
        </section>
        <section className="card obs-card" aria-labelledby="obs-act-h">
          <div className="obs-section-head">
            <h2 className="h2" id="obs-act-h">{t("activityTitle")}</h2>
            <span className="meta">{t("activityLimit")}</span>
          </div>
          {activities.length ? (
            <VirtualList label={t("activityTitle")} count={activities.length} estimate={54} className="obs-feed">
              {(index) => {
                const item = activities[index];
                return {
                  key: item.id,
                  className: "obs-feed-row",
                  content: (
                    <>
                      <span className="obs-cell mono">{formatClock(item.createdAt, locale)}</span>
                      <b className="obs-title" title={item.conversationTitle}>{item.kind}</b>
                      <span className="obs-cell obs-payload">{previewPayload(item.payload)}</span>
                    </>
                  ),
                };
              }}
            </VirtualList>
          ) : <p className="obs-empty">{t("noActivity")}</p>}
        </section>
        <section className="card obs-card" aria-labelledby="obs-log-h">
          <div className="obs-section-head">
            <h2 className="h2" id="obs-log-h">{t("logTitle")}</h2>
            <span className="meta">{t("logLimit")}</span>
          </div>
          {sessionLogs.length ? (
            <VirtualList label={t("logTitle")} count={sessionLogs.length} estimate={44} className="obs-feed">
              {(index) => {
                const item = sessionLogs[index];
                return {
                  key: item.id,
                  className: "obs-log-row",
                  content: (
                    <>
                      <span><Pill tone={logTone(item.level)}>{item.level}</Pill></span>
                      <span className="obs-payload">{item.message}</span>
                    </>
                  ),
                };
              }}
            </VirtualList>
          ) : <p className="obs-empty">{t("noLogs")}</p>}
        </section>
      </div>
      {history ? <ObservabilityHistory {...history} /> : (
        <section className="obs-gaps" aria-labelledby="obs-gaps-h">
          <h2 className="obs-sr" id="obs-gaps-h">{t("gapsTitle")}</h2>
          {GAPS.map((key) => (
            <div className="card obs-gap" key={key}>
              <span className="obs-cell">{t(key)}</span>
              <b>{t("unavailable")}</b>
            </div>
          ))}
        </section>
      )}
    </section>
  );
}

function Kpi({ label, value }: { label: string; value: number }) {
  return <div className="kpi"><span className="obs-cell">{label}</span><b>{value}</b></div>;
}

interface VirtualRow { key: string; className: string; content: ReactNode }

/** Lista virtualizada accesible: el contenedor desplazable es enfocable (axe scrollable-region-focusable). */
function VirtualList({ label, count, estimate, className, children }: {
  label: string; count: number; estimate: number; className: string; children: (index: number) => VirtualRow;
}) {
  const parentRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count,
    getScrollElement: () => parentRef.current,
    estimateSize: () => estimate,
    overscan: 8,
    initialRect: { width: 800, height: 600 },
  });
  return (
    <div ref={parentRef} className={`obs-virtual ${className}`} role="list" aria-label={label} tabIndex={0}>
      <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
        {virtualizer.getVirtualItems().map((virtualRow) => {
          const row = children(virtualRow.index);
          return (
            <div className={row.className} role="listitem" key={row.key} style={{ transform: `translateY(${virtualRow.start}px)` }}>
              {row.content}
            </div>
          );
        })}
      </div>
    </div>
  );
}
