// Inicio: catalogo persistido con controles explicitos sobre la mision seleccionada.
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { MissionCatalogRow } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { missionStatusFrom, statusTone } from "./missionModel";
import { requestMissionCatalog, requestMissionReport, saveMissionReport, resumeMission, cancelMission } from "./missionCatalogRuntime";

export function HomeMissions() {
  const { t, i18n } = useTranslation("mission");
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const controls = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.mission_controls === 1);
  const [resuming, setResuming] = useState<string | null>(null);
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.mission_catalog === 1);
  // Cualquier conversacion conocida sirve de ancla: el catalogo no depende de ella.
  const anchor = useNexoStore((state) => state.activeConversationId ?? state.conversationOrder.find((id) => state.conversationsById[id]?.summary.archived_at === null) ?? null);
  const activate = useNexoStore((state) => state.activateConversation);
  const navigate = useUiStore((state) => state.navigate);
  const enabled = ready && supported && anchor !== null;
  const [rows, setRows] = useState<MissionCatalogRow[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [exporting, setExporting] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);
  const controlAbort = useRef<AbortController | null>(null);

  const load = useCallback((offset: number) => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    if (!enabled || anchor === null) return;
    setLoading(true); setError(false);
    void requestMissionCatalog(anchor, offset, controller.signal)
      .then((catalog) => {
        if (controller.signal.aborted) return;
        setRows((previous) => offset === 0 ? catalog.missions : [...previous, ...catalog.missions.filter((row) => !previous.some((item) => item.mission_id === row.mission_id))]);
        setNext(catalog.next_offset); setTruncated(catalog.truncated);
      })
      .catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [enabled, anchor]);

  useEffect(() => { load(0); return () => { current.current?.abort(); controlAbort.current?.abort(); }; }, [load]);

  const controlMission = (row: MissionCatalogRow, operation: typeof resumeMission) => {
    controlAbort.current?.abort();
    const controller = new AbortController(); controlAbort.current = controller;
    setResuming(row.mission_id); setError(false);
    void operation(row.conversation_id, row.mission_id, controller.signal)
      .then(() => { if (!controller.signal.aborted) load(0); })
      .catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setResuming(null); });
  };

  const exportReport = (row: MissionCatalogRow) => {
    setExporting(row.mission_id); setError(false);
    void requestMissionReport(row.conversation_id, row.mission_id)
      .then(saveMissionReport)
      .catch(() => setError(true))
      .finally(() => setExporting(null));
  };

  if (!enabled) return null;
  const formatter = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });
  const when = (value: string) => { const time = Date.parse(value); return Number.isFinite(time) ? formatter.format(time) : value; };
  return (
    <section className="card home-activity home-missions" aria-label={t("catalog.title")} aria-busy={loading || undefined}>
      <div className="home-missions-head">
        <h2 className="home-act-h">{t("catalog.title")}</h2>
        <button type="button" className="btn sm" disabled={loading} onClick={() => load(0)}>{t("catalog.refresh")}</button>
      </div>
      {rows.length === 0 && !loading && !error ? <p className="meta">{t("catalog.empty")}</p> : null}
      {rows.length > 0 ? (
        <ul className="home-missions-list">
          {rows.map((row) => {
            const status = missionStatusFrom(row.status);
            return (
              <li key={row.mission_id} className="home-mission">
                <span className="home-mission-goal">{row.goal}</span>
                <span className="meta">
                  <span className={`pill ${statusTone(status)}`}>{t(`status.${status}`)}</span>{" "}
                  {row.conversation_title}{row.archived ? ` · ${t("catalog.archived")}` : ""} · <time dateTime={row.updated_at}>{when(row.updated_at)}</time>
                </span>
                <span className="home-mission-actions">
                  <button type="button" className="btn sm" disabled={row.archived} title={row.archived ? t("catalog.archivedHint") : undefined}
                    onClick={() => { navigate("conversation"); activate(row.conversation_id); }}>{t("catalog.open")}</button>
                  {controls && (row.status === "blocked" || row.status === "interrupted") ? <button type="button" className="btn sm" disabled={resuming !== null || row.archived}
                    onClick={() => controlMission(row, resumeMission)}>{t("catalog.resume")}</button> : null}
                  {controls && ["created", "understanding", "gathering_context", "planning", "executing", "patching", "validating", "repairing", "blocked", "awaiting_approval", "interrupted"].includes(row.status) ? <button type="button" className="btn sm" disabled={resuming !== null || row.archived}
                    onClick={() => controlMission(row, cancelMission)}>{t("catalog.cancel")}</button> : null}
                  <button type="button" className="btn sm" disabled={exporting !== null || row.archived} title={row.archived ? t("catalog.archivedHint") : undefined}
                    aria-label={t("catalog.exportLabel", { goal: row.goal })} onClick={() => exportReport(row)}>
                    {exporting === row.mission_id ? t("catalog.exporting") : t("catalog.export")}
                  </button>
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
      {next !== null ? <button type="button" className="btn sm" disabled={loading} onClick={() => load(next)}>{t("catalog.more")}</button> : null}
      {loading ? <p className="meta" role="status">{t("catalog.loading")}</p> : null}
      {truncated ? <p className="meta">{t("catalog.truncated")}</p> : null}
      {error ? <p className="meta" role="alert">{t("catalog.failed")}</p> : null}
    </section>
  );
}
