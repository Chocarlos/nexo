/** Read-only, bounded projections. No command arguments, patches or local paths are exposed. */
interface Meta { available: boolean; reason: string | null; truncated: boolean; job_id: string | null }
export interface SubagentRow { task_id: string; role: string; state: "pending" | "running" | "completed" | "blocked" | "failed" | "cancelled" | "unknown"; summary: string; proposed_patch: boolean }
export interface ProcessRow { id: string; command: string; state: "running" | "exited" | "cancelled" | "failed" | "unknown"; exit_code: number | null; log_tail?: string }
export interface PatchRow { patch_id: string; applied_at: string; file_count: number; validation: "passed" | "failed" | "pending" | "unknown"; rollback_status: "none" | "rolled_back" | "rollback_failed" | "unknown" }
export type MissionExtrasSnapshot = Meta & (
  { kind: "subagents"; rows: SubagentRow[] } | { kind: "processes"; rows: ProcessRow[] } | { kind: "patches"; rows: PatchRow[] }
);
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const text = (value: unknown, cap: number) => typeof value === "string" && value.length <= cap;
const integer = (value: unknown) => typeof value === "number" && Number.isSafeInteger(value);
export function isMissionExtrasSnapshot(value: unknown): value is MissionExtrasSnapshot {
  if (!record(value) || typeof value.available !== "boolean" || typeof value.truncated !== "boolean"
    || (value.reason !== null && !text(value.reason, 80)) || (value.job_id !== null && !text(value.job_id, 128))
    || !Array.isArray(value.rows) || value.rows.length > 24 || (!value.available && value.rows.length > 0)) return false;
  const rows = value.rows;
  if (value.kind === "subagents") return rows.every((row) => record(row) && text(row.task_id, 128) && text(row.role, 80)
    && typeof row.state === "string" && ["pending", "running", "completed", "blocked", "failed", "cancelled", "unknown"].includes(row.state)
    && text(row.summary, 600) && typeof row.proposed_patch === "boolean");
  if (value.kind === "processes") return rows.every((row) => record(row) && text(row.id, 128) && text(row.command, 600)
    && typeof row.state === "string" && ["running", "exited", "cancelled", "failed", "unknown"].includes(row.state) && (row.exit_code === null || integer(row.exit_code)) && (row.log_tail === undefined || text(row.log_tail, 2000)));
  if (value.kind === "patches") return rows.every((row) => record(row) && text(row.patch_id, 128) && text(row.applied_at, 80)
    && integer(row.file_count) && Number(row.file_count) >= 0 && typeof row.validation === "string" && ["passed", "failed", "pending", "unknown"].includes(row.validation)
    && typeof row.rollback_status === "string" && ["none", "rolled_back", "rollback_failed", "unknown"].includes(row.rollback_status));
  return false;
}
export function pickMissionExtrasSnapshot(value: MissionExtrasSnapshot): MissionExtrasSnapshot {
  const meta = { available: value.available, reason: value.reason, truncated: value.truncated, job_id: value.job_id };
  switch (value.kind) {
    case "subagents": return { ...meta, kind: value.kind, rows: value.rows.map((r) => ({ task_id: r.task_id, role: r.role, state: r.state, summary: r.summary, proposed_patch: r.proposed_patch })) };
    case "processes": return { ...meta, kind: value.kind, rows: value.rows.map((r) => ({ id: r.id, command: r.command, state: r.state, exit_code: r.exit_code, ...(r.log_tail !== undefined ? { log_tail: r.log_tail } : {}) })) };
    case "patches": return { ...meta, kind: value.kind, rows: value.rows.map((r) => ({ patch_id: r.patch_id, applied_at: r.applied_at, file_count: r.file_count, validation: r.validation, rollback_status: r.rollback_status })) };
  }
}
