import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isDiagnosticsReport, isDiagnosticsView, type DiagnosticsCheck, type DiagnosticsReport, type DiagnosticsView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { useNexoStore } from "../store";
import { DiagnosticsScreen } from "./DiagnosticsScreen";
import { DiagnosticsActions } from "./DiagnosticsActions";
import { ReleaseChannel } from "./ReleaseChannel";

/** Composición de producción: añade el estado del producto si el motor anuncia `diagnostics_view`. */
export function RuntimeDiagnosticsScreen() {
  const { t } = useTranslation("diagnostics");
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.diagnostics_view === 1);
  const actions = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.diagnostics_actions === 1);
  const channel = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.release_channel === 1);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const owner = JSON.stringify([id, root]);
  const enabled = ready && supported && !!id;
  const [received, setReceived] = useState<{ owner: string; view: DiagnosticsView } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState<"doctor" | "product" | null>(null);
  const [progress, setProgress] = useState<DiagnosticsCheck[]>([]);
  const [report, setReport] = useState<{ owner: string; report: DiagnosticsReport } | null>(null);
  const current = useRef<AbortController | null>(null);
  const runScope = useRef<AbortController | null>(null);

  const failure = useCallback((value: unknown): string => {
    const message = value instanceof Error ? value.message : String(value);
    return t(`product.failure.${message}`, { defaultValue: message });
  }, [t]);

  const load = useCallback((): void => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    setError(null);
    const bridge = getBridge();
    if (!enabled || !id || !bridge?.requestView) { setLoading(false); return; }
    setLoading(true);
    void runRuntimeRequest(id, (requestId) => { bridge.requestView!(id, "diagnostics.get", requestId); },
      (event) => event.type === "diagnostics.snapshot" ? { diagnostics: event.diagnostics } : undefined,
      { signal: controller.signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 })
      .then((result) => {
        if (controller.signal.aborted) return;
        if (!isDiagnosticsView(result.diagnostics)) throw new Error("invalid-diagnostics");
        setReceived({ owner, view: result.diagnostics });
      })
      .catch((value: unknown) => { if (!controller.signal.aborted) setError(failure(value)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [enabled, id, owner, failure]);

  useEffect(() => { load(); return () => current.current?.abort(); }, [load]);
  useEffect(() => () => runScope.current?.abort(), [owner]);

  const run = (check: "doctor" | "product"): void => {
    const bridge = getBridge();
    if (!id || !bridge?.requestView || running) return;
    const controller = new AbortController(); runScope.current = controller;
    const requestId = `desktop-view-${globalThis.crypto.randomUUID()}`;
    const startedFor = owner;
    setRunning(check); setProgress([]); setError(null);
    const offProgress = bridge.onEvent((event) => {
      if (event.type === "diagnostics.progress" && event.id === requestId && event.conversation_id === id) setProgress((items) => [...items, event.check]);
    });
    void runRuntimeRequest(id, (rid) => { bridge.requestView!(id, "diagnostics.run", rid, { check }); },
      (event) => event.type === "diagnostics.report" ? { report: event.report } : undefined,
      { signal: controller.signal, requestId, timeoutMs: 300_000 })
      .then((result) => {
        if (!isDiagnosticsReport(result.report)) throw new Error("invalid-diagnostics");
        if (!controller.signal.aborted) setReport({ owner: startedFor, report: result.report });
      })
      .catch((value: unknown) => { if (!controller.signal.aborted) setError(failure(value)); })
      .finally(() => { offProgress(); if (!controller.signal.aborted) setRunning(null); });
  };

  if (!enabled) return <DiagnosticsScreen />;
  const view = received?.owner === owner ? received.view : null;
  // Licencia, paquetes locales y canal viven dentro de la columna de Diagnostico (no como hermanos de la pantalla).
  const maintenance = id && (actions || channel) ? (
    <>
      {actions ? <DiagnosticsActions key={`actions-${owner}`} conversationId={id} onChanged={load} license={view?.license ?? null} /> : null}
      {channel ? <ReleaseChannel key={`channel-${owner}`} conversationId={id} /> : null}
    </>
  ) : null;
  return (
    <DiagnosticsScreen maintenance={maintenance} product={{
      view, loading, error, running, progress,
      report: report?.owner === owner ? report.report : null, onRefresh: load, onRun: run,
    }} />
  );
}
