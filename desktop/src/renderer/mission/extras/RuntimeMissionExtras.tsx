import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { isMissionExtrasSnapshot, type MissionExtrasSnapshot, type MissionReport } from "../../../shared/protocol";
import { getBridge } from "../../bridge";
import { runRuntimeRequest } from "../../runtimeTool";
import { useNexoStore } from "../../store";
import { Button } from "../../ui";
import { requestMissionReport, saveMissionReport } from "../missionCatalogRuntime";
import { MissionExtras } from "./MissionExtras";
import { useProcessOutput } from "./useProcessOutput";

type Kind = MissionExtrasSnapshot["kind"];
const REQUESTS = { subagents: "mission.subagents.get", processes: "proc.list", patches: "patch.list" } as const;
interface ViewState { owner: string; subagents?: MissionExtrasSnapshot; processes?: MissionExtrasSnapshot; patches?: MissionExtrasSnapshot; report?: MissionReport; errors: string[]; loading: boolean }

export function RuntimeMissionExtras({ conversationId, missionId, onInsertCommand, onOpenDiagnostics }: {
  conversationId: string; missionId?: string; onInsertCommand?: (text: string) => void; onOpenDiagnostics?: () => void;
}) {
  const { t } = useTranslation("missionExtras");
  const capabilities = useNexoStore((s) => s.capabilities);
  const sidecar = useNexoStore((s) => s.sidecarState);
  const features = capabilities?.features as Record<string, unknown> | undefined;
  const enabled = features?.mission_extras === 1 && sidecar === "ready";
  const reportEnabled = features?.mission_catalog === 1 && sidecar === "ready";
  const output = useProcessOutput(conversationId, features?.process_output === 1 && sidecar === "ready");
  const [scopeEpoch, setScopeEpoch] = useState(0);
  const owner = `${conversationId}:${missionId ?? ""}:${sidecar}:${enabled}:${reportEnabled}:${scopeEpoch}`;
  const [state, setState] = useState<ViewState>({ owner: "", errors: [], loading: false });
  const [refresh, setRefresh] = useState(0);
  const view = state.owner === owner ? state : { owner, errors: [], loading: enabled };

  useEffect(() => getBridge()?.onEvent((event) => {
    if (event.type === "conversation.scope" && event.conversation_id === conversationId) setScopeEpoch((n) => n + 1);
  }), [conversationId]);

  useEffect(() => {
    const controller = new AbortController();
    const bridge = getBridge();
    let inFlight = false;
    setState({ owner, errors: [], loading: enabled });
    const update = (patch: Partial<ViewState>) => {
      if (!controller.signal.aborted) setState((current) => ({ ...current, ...patch, owner }));
    };
    const load = async (withReport: boolean) => {
      if (inFlight || controller.signal.aborted) return;
      if (!bridge?.requestView) {
        update({ loading: false, errors: enabled ? ["subagents", "processes", "patches"] : reportEnabled && missionId ? ["report"] : [] });
        return;
      }
      inFlight = true;
      update({ loading: true, errors: [] });
      const errors: string[] = [];
      const reads = enabled ? (Object.keys(REQUESTS) as Kind[]).map(async (kind) => {
        try {
          const response = await runRuntimeRequest(conversationId,
            (id) => { bridge.requestView!(conversationId, REQUESTS[kind], id, kind === "subagents" && missionId ? { mission_id: missionId } : {}); },
            (event) => event.type === "mission.extras.snapshot" && isMissionExtrasSnapshot(event.extras) && event.extras.kind === kind ? { extras: event.extras } : undefined,
            { signal: controller.signal, requestId: `desktop-view-${crypto.randomUUID()}`, timeoutMs: 15_000 });
          if (!isMissionExtrasSnapshot(response.extras)) throw new Error("invalid-snapshot");
          update({ [kind]: response.extras });
        } catch {
          errors.push(kind);
          update({ [kind]: undefined });
        }
      }) : [];
      if (withReport && reportEnabled && missionId) reads.push((async () => {
        try { update({ report: await requestMissionReport(conversationId, missionId, controller.signal) }); }
        catch { errors.push("report"); update({ report: undefined }); }
      })());
      await Promise.all(reads);
      inFlight = false;
      update({ loading: false, errors });
    };
    void load(true);
    // No overlap and no background work when the Plan panel is unmounted.
    const timer = enabled ? setInterval(() => { void load(false); }, 5_000) : undefined;
    return () => { controller.abort(); clearInterval(timer); };
  }, [conversationId, missionId, enabled, reportEnabled, owner, refresh]);

  const sub = view.subagents?.kind === "subagents" && view.subagents.available ? view.subagents : undefined;
  const proc = view.processes?.kind === "processes" && view.processes.available ? view.processes : undefined;
  const patch = view.patches?.kind === "patches" && view.patches.available ? view.patches : undefined;
  const snapshots = [view.subagents, view.processes, view.patches];
  return (
    <div>
      {enabled || reportEnabled ? <Button size="sm" isDisabled={view.loading} onPress={() => setRefresh((n) => n + 1)}>{t("refresh")}</Button> : null}
      {view.loading ? <p role="status">{t("loading")}</p> : null}
      {view.errors.length ? <p role="alert">{t("loadFailed", { sections: view.errors.map((kind) => t(`sections.${kind}`)).join(", ") })}</p> : null}
      {snapshots.some((s) => s?.truncated || s?.reason) ? <p className="meta">{t("partial")}</p> : null}
      {sub?.job_id ? <p className="meta mono">{t("recordedJob", { id: sub.job_id })}</p> : null}
      <MissionExtras
        subagents={sub ? { jobId: sub.job_id ?? "", runs: sub.rows.map((r) => ({ taskId: r.task_id, role: r.role, state: r.state === "completed" ? "done" : r.state, summary: r.summary, proposedPatch: r.proposed_patch })) } : undefined}
        processes={proc ? { processes: proc.rows.map((r) => ({ id: r.id, command: r.command, state: r.state, exitCode: r.exit_code, logTail: r.log_tail })) } : undefined}
        processLogs={output.logs} outputStatus={output.status}
        patches={patch ? { patches: patch.rows.map((r) => ({ patchId: r.patch_id, appliedAt: r.applied_at, fileCount: r.file_count, validation: r.validation, rolledBack: r.rollback_status === "rolled_back", rollbackFailed: r.rollback_status === "rollback_failed" })) } : undefined}
        summaryReport={view.report}
        onDownloadReport={view.report ? () => saveMissionReport(view.report!) : undefined}
        onInsertCommand={onInsertCommand} onOpenDiagnostics={onOpenDiagnostics}
      />
    </div>
  );
}
