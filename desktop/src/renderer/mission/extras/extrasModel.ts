// View models for mission cards. RuntimeMissionExtras maps negotiated, bounded wire
// snapshots to these types. Missing snapshots remain distinct from empty results.
import type { PublicCommandDescriptor } from "../../../shared/protocol";

export type SubagentState = "pending" | "running" | "done" | "blocked" | "failed" | "cancelled" | "unknown";
export interface SubagentRun { taskId?: string; role: string; state: SubagentState; summary?: string; proposedPatch: boolean }
/** F44-10: mission.subagents.run (propuesto). */
export interface SubagentsSnapshot { jobId: string; runs: SubagentRun[] }

/** Archivos que el runtime sirve de un informe (nexo/http_handlers/transport.py). */
export const REPORT_FILES = ["report.md", "report.json", "safe_diff.patch", "timeline.jsonl"] as const;
export type ReportFile = (typeof REPORT_FILES)[number];
/** F44-11: mission.report / report.reveal (propuestos). */
export interface MissionReportSnapshot { jobId: string; generatedAt: string; files: ReportFile[] }

export type ProcessState = "running" | "exited" | "stopped" | "failed" | "cancelled" | "unknown";
export interface BackgroundProcess { id: string; command: string; state: ProcessState; exitCode?: number | null; logTail?: string }
/** F44-12: proc.list (propuesto). */
export interface BackgroundProcessesSnapshot { processes: BackgroundProcess[] }

export type PatchValidation = "passed" | "failed" | "none" | "pending" | "unknown";
/** Solo ids y metadatos: el registro del runtime guarda hashes de rutas, no contenido. */
export interface PatchRecord { patchId: string; appliedAt: string; fileCount: number; validation: PatchValidation; rolledBack: boolean; rollbackFailed?: boolean }
/** F45-05: patch.list (propuesto). */
export interface PatchHistorySnapshot { patches: PatchRecord[] }

/** F45-08: hoy no hay soporte; el tipo deja la forma lista para git.pr.create (pospuesto). */
export interface PullRequestSupport { supported: boolean; destination?: string }

/** Un comando slash publico esta disponible si el catalogo de la conversacion lo marca asi. */
export function commandAvailable(commands: readonly PublicCommandDescriptor[], name: string): boolean {
  return commands.some((command) => command.name === name && command.available);
}

/** Nombre base de un texto de comando: «/mission subagents » -> «/mission». */
export function baseCommand(text: string): string {
  return text.trim().split(/\s+/)[0] ?? "";
}
