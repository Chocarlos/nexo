// Mission cards consume explicit snapshots; missing sources and empty results differ.
// Commands offered as fallback only edit the composer. Runtime data is loaded by
// RuntimeMissionExtras with conversation and request correlation.
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../../store";
import type { MissionReport } from "../../../shared/protocol";
import { Button, ConfirmDialog, Icon, Pill, type PillTone } from "../../ui";
import type { IconName } from "../../ui/iconPaths";
import {
  baseCommand, commandAvailable, REPORT_FILES, type BackgroundProcess, type BackgroundProcessesSnapshot, type MissionReportSnapshot,
  type PatchHistorySnapshot, type PullRequestSupport, type SubagentsSnapshot,
} from "./extrasModel";
import "./extras.css";
import type { ProcessLogs, OutputStatus } from "./useProcessOutput";

function Card({ id, icon, title, children }: { id: string; icon: IconName; title: string; children: ReactNode }) {
  return (
    <section className="card mx-card" aria-labelledby={id}>
      <div className="mx-head">
        <Icon name={icon} />
        <h3 className="h2 mx-title" id={id}>{title}</h3>
      </div>
      {children}
    </section>
  );
}

/** Estado honesto: no llegan datos; con comando disponible, boton que solo lo inserta. */
function Unavailable({ message, command, onInsertCommand }: { message: string; command?: string; onInsertCommand?: (text: string) => void }) {
  const { t } = useTranslation("missionExtras");
  const commands = useNexoStore((s) => s.commands);
  const available = command ? commandAvailable(commands, baseCommand(command)) : false;
  return (
    <div className="mx-empty">
      <Pill tone="mut">{t("unavailable")}</Pill>
      <p className="meta">{message}</p>
      {command && onInsertCommand ? (
        available ? (
          <div className="mx-action">
            <Button size="sm" icon="terminal" onPress={() => onInsertCommand(command)}>{t("insert", { command: command.trim() })}</Button>
            <span className="meta">{t("insertHint")}</span>
          </div>
        ) : (
          <p className="meta">{t("commandMissing", { command: baseCommand(command) })}</p>
        )
      ) : null}
    </div>
  );
}

interface Common { onInsertCommand?: (text: string) => void }

export function SubagentsPanel({ snapshot, onInsertCommand }: Common & { snapshot?: SubagentsSnapshot | null }) {
  const { t } = useTranslation("missionExtras");
  const tone: Record<string, PillTone> = { pending: "mut", running: "acc", done: "ok", blocked: "warn", failed: "bad", cancelled: "mut", unknown: "mut" };
  return (
    <Card id="mx-sub" icon="fork" title={t("subagents.title")}>
      {!snapshot ? (
        <Unavailable message={t("subagents.empty")} command="/mission subagents " onInsertCommand={onInsertCommand} />
      ) : snapshot.runs.length === 0 ? <p className="meta">{t("subagents.noRecords")}</p> : (
        <>
          <ul className="mx-list" aria-label={t("subagents.runsLabel")}>
            {snapshot.runs.map((run) => (
              <li key={run.taskId ?? run.role} className="mx-row">
                <div className="mx-row__text">
                  <span className="mono">{run.role}</span>
                  {run.summary ? <span className="meta">{run.summary}</span> : null}
                  <span className="meta">{run.proposedPatch ? t("subagents.patchStaged") : t("subagents.noPatch")}</span>
                </div>
                <Pill tone={tone[run.state] ?? "mut"}>{t(`subagents.states.${run.state}`)}</Pill>
              </li>
            ))}
          </ul>
          <p className="meta">{t("subagents.note")}</p>
        </>
      )}
    </Card>
  );
}

export function MissionReportCard({ snapshot, summary, onInsertCommand, onReveal, onDownload }: Common & { snapshot?: MissionReportSnapshot | null; summary?: MissionReport | null; onReveal?: () => void; onDownload?: () => void }) {
  const { t } = useTranslation("missionExtras");
  return (
    <Card id="mx-report" icon="file" title={t("report.title")}>
      {summary ? (
        <>
          <p className="meta">{t("report.summaryNote")}</p>
          {summary.truncated ? <p className="meta">{t("truncated")}</p> : null}
          <details><summary>{t("report.read")}</summary><pre className="mono">{summary.content}</pre></details>
          {onDownload ? <Button size="sm" icon="file" onPress={onDownload}>{t("report.download")}</Button> : null}
        </>
      ) : !snapshot ? (
        <Unavailable message={t("report.empty")} command="/mission report " onInsertCommand={onInsertCommand} />
      ) : (
        <>
          <p className="meta">{t("report.generated", { when: snapshot.generatedAt })}</p>
          <ul className="mx-list" aria-label={t("report.filesLabel")}>
            {REPORT_FILES.filter((name) => snapshot.files.includes(name)).map((name) => (
              <li key={name} className="mx-row">
                <span className="mono">{name}</span>
                <span className="meta">{t(`report.kinds.${name}`)}</span>
              </li>
            ))}
          </ul>
          {onReveal ? <div><Button size="sm" icon="folderOpen" onPress={onReveal}>{t("report.reveal")}</Button></div> : null}
        </>
      )}
    </Card>
  );
}

export function BackgroundProcesses({ snapshot, onInsertCommand, onStop, logs = {}, outputStatus }: Common & { snapshot?: BackgroundProcessesSnapshot | null; onStop?: (id: string) => void; logs?: ProcessLogs; outputStatus?: OutputStatus }) {
  const { t } = useTranslation("missionExtras");
  const tone: Record<string, PillTone> = { running: "ok", exited: "mut", stopped: "mut", failed: "bad", cancelled: "mut", unknown: "mut" };
  // Detener es irreversible: siempre pasa por una confirmacion explicita con el comando a la vista.
  const [pendingStop, setPendingStop] = useState<BackgroundProcess | null>(null);
  return (
    <Card id="mx-proc" icon="activity" title={t("proc.title")}>
      {outputStatus ? <p className="meta">{t(`proc.output.${outputStatus}`)}</p> : null}
      {!snapshot ? (
        <Unavailable message={t("proc.empty")} command="/proc list" onInsertCommand={onInsertCommand} />
      ) : snapshot.processes.length === 0 ? <p className="meta">{t("proc.noRecords")}</p> : (
        <ul className="mx-list" aria-label={t("proc.listLabel")}>
          {snapshot.processes.map((proc) => (
            <li key={proc.id} className="mx-row">
              <div className="mx-row__text">
                <span className="mono">{proc.command}</span>
                {(logs[proc.id]?.state ?? proc.state) !== "running" && (logs[proc.id]?.exitCode ?? proc.exitCode) != null ? <span className="meta">{t("proc.exit", { code: logs[proc.id]?.exitCode ?? proc.exitCode })}</span> : null}
                {logs[proc.id]?.lines.length || proc.logTail ? <details><summary>{t(logs[proc.id]?.lines.length ? "proc.output.read" : "proc.output.tail")}</summary><pre className="mono">{logs[proc.id]?.lines.length ? logs[proc.id].lines.join("") : proc.logTail}</pre></details> : null}
                {logs[proc.id]?.dropped ? <span className="meta">{t("proc.output.dropped", { count: logs[proc.id].dropped })}</span> : null}
              </div>
              <Pill tone={tone[logs[proc.id]?.state ?? proc.state] ?? "mut"}>{t(`proc.states.${logs[proc.id]?.state ?? proc.state}`)}</Pill>
              {proc.state === "running" && onStop ? (
                <Button size="sm" variant="danger" aria-label={t("proc.stop", { command: proc.command })} onPress={() => setPendingStop(proc)}>
                  {t("proc.stopShort")}
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {onStop ? (
        <ConfirmDialog
          open={pendingStop !== null}
          onOpenChange={(open) => { if (!open) setPendingStop(null); }}
          title={t("proc.confirmTitle", { command: pendingStop?.command ?? "" })}
          confirmLabel={t("proc.confirmAction")}
          danger
          onConfirm={() => { if (pendingStop) onStop(pendingStop.id); }}
        >
          {t("proc.confirmBody")}
        </ConfirmDialog>
      ) : null}
    </Card>
  );
}

export function PatchHistory({ snapshot }: { snapshot?: PatchHistorySnapshot | null }) {
  const { t } = useTranslation("missionExtras");
  const tone: Record<string, PillTone> = { passed: "ok", failed: "bad", none: "mut", pending: "mut", unknown: "mut" };
  return (
    <Card id="mx-patches" icon="diff" title={t("patches.title")}>
      {!snapshot ? (
        <Unavailable message={t("patches.empty")} />
      ) : snapshot.patches.length === 0 ? <p className="meta">{t("patches.noRecords")}</p> : (
        <>
          <ul className="mx-list" aria-label={t("patches.listLabel")}>
            {snapshot.patches.map((patch) => (
              <li key={patch.patchId} className="mx-row">
                <div className="mx-row__text">
                  <span className="mono">{patch.patchId}</span>
                  <span className="meta">{patch.appliedAt} · {t("patches.files", { count: patch.fileCount })}</span>
                </div>
                <Pill tone={tone[patch.validation] ?? "mut"}>{t(`patches.validation.${patch.validation}`)}</Pill>
                {patch.rolledBack ? <Pill tone="warn">{t("patches.rolledBack")}</Pill> : null}
                {patch.rollbackFailed ? <Pill tone="bad">{t("patches.rollbackFailed")}</Pill> : null}
              </li>
            ))}
          </ul>
          <p className="meta">{t("patches.note")}</p>
        </>
      )}
    </Card>
  );
}

/** Crear una PR real es externo e irreversible: hoy sin soporte, boton siempre deshabilitado. */
export function PullRequestCard({ support }: { support?: PullRequestSupport }) {
  const { t } = useTranslation("missionExtras");
  return (
    <Card id="mx-pr" icon="branch" title={t("pr.title")}>
      <p className="meta">{t("pr.body")}</p>
      <dl className="mx-dest">
        <dt>{t("pr.destination")}</dt>
        <dd className="mono">{support?.destination ?? t("pr.destinationNone")}</dd>
      </dl>
      <div className="mx-action">
        <Button size="sm" icon="branch" isDisabled>{t("pr.create")}</Button>
        <Pill tone="mut">{t("unavailable")}</Pill>
      </div>
      <p className="meta">{t("pr.unsupported")}</p>
    </Card>
  );
}

/** F410-10: la TUI no se replica; su equivalente honesto es Diagnostico. */
export function StateViewsNote({ onOpenDiagnostics }: { onOpenDiagnostics?: () => void }) {
  const { t } = useTranslation("missionExtras");
  return (
    <Card id="mx-states" icon="shieldOk" title={t("states.title")}>
      <p className="meta">{t("states.body")}</p>
      {onOpenDiagnostics ? (
        <div className="mx-action">
          <Button size="sm" icon="shieldOk" onPress={onOpenDiagnostics}>{t("states.open")}</Button>
        </div>
      ) : null}
    </Card>
  );
}

export interface MissionExtrasProps extends Common {
  subagents?: SubagentsSnapshot | null;
  report?: MissionReportSnapshot | null;
  summaryReport?: MissionReport | null;
  onDownloadReport?: () => void;
  processes?: BackgroundProcessesSnapshot | null;
  processLogs?: ProcessLogs;
  outputStatus?: OutputStatus;
  patches?: PatchHistorySnapshot | null;
  pullRequest?: PullRequestSupport;
  onReveal?: () => void;
  onStopProcess?: (id: string) => void;
  onOpenDiagnostics?: () => void;
}

/** Conjunto completo, para montarlo de una vez en la pantalla de mision. */
export function MissionExtras(props: MissionExtrasProps) {
  const { onInsertCommand } = props;
  return (
    <div className="mx-grid">
      <SubagentsPanel snapshot={props.subagents} onInsertCommand={onInsertCommand} />
      <MissionReportCard snapshot={props.report} summary={props.summaryReport} onDownload={props.onDownloadReport} onInsertCommand={onInsertCommand} onReveal={props.onReveal} />
      <BackgroundProcesses snapshot={props.processes} onInsertCommand={onInsertCommand} onStop={props.onStopProcess} logs={props.processLogs} outputStatus={props.outputStatus} />
      <PatchHistory snapshot={props.patches} />
      <PullRequestCard support={props.pullRequest} />
      <StateViewsNote onOpenDiagnostics={props.onOpenDiagnostics} />
    </div>
  );
}
