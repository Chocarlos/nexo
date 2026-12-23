// Modelo puro de la pantalla de Diagnostico: clasifica las claves REALES que informa el
// runtime (snapshot de `status`, `conversation.scope`, capacidades del `ready`) en filas
// etiquetables, listas y claves desconocidas (que van a «Detalles tecnicos»). No inventa
// campos: lo que el runtime no envia no aparece.

/** Claves escalares conocidas del snapshot (nexo/runtime/state.py: RuntimeSnapshot.to_dict). */
export const SNAPSHOT_SCALARS = [
  "active_job_id", "active_objective", "active_status", "active_phase", "active_mode",
  "progress_percent", "next_action", "last_event", "validation_status", "confidence",
  "blocked_reason", "recommended_next_action", "risk_summary", "pending_approvals_count",
  "can_continue", "queued_count", "running_count", "blocked_count", "completed_count",
  "last_tick_at", "last_error", "report_path", "artifacts_path", "dashboard_url_hint",
] as const;
export const SNAPSHOT_LISTS = ["active_plan", "mission_todos", "files_read", "files_modified", "tests_run"] as const;

/** Claves conocidas de conversation.scope (nexo/conversation_scope.py + working_directories del bridge). */
export const SCOPE_SCALARS = [
  "title", "project_id", "primary_working_directory", "permission_mode", "reasoning_effort",
  "model_target_id", "scratch_directory",
] as const;
export const SCOPE_LISTS = ["additional_working_directories"] as const;

export const CAPABILITY_KEYS = ["streaming", "network", "processing", "core", "features", "requests", "events"] as const;

export interface CapabilitySummary {
  readonly requests: readonly unknown[] | null;
  readonly events: readonly unknown[] | null;
  /** Features opcionales negociadas (nombre -> version); null si el motor no las informa. */
  readonly features: readonly { readonly name: string; readonly version: number }[] | null;
}

/**
 * Lee las capacidades del `ready`: protocolo 0.7 (`core.requests`/`core.events` + `features`)
 * y, por tolerancia, el formato plano anterior (`requests`/`events` en la raiz).
 */
export function summarizeCapabilities(capabilities: Json | null | undefined): CapabilitySummary {
  if (!capabilities) return { requests: null, events: null, features: null };
  const core = isRecord(capabilities.core) ? capabilities.core : capabilities;
  const requests = Array.isArray(core.requests) ? core.requests : null;
  const events = Array.isArray(core.events) ? core.events : null;
  const raw = capabilities.features;
  const features = isRecord(raw)
    ? Object.entries(raw)
      .filter((entry): entry is [string, number] => typeof entry[1] === "number" && Number.isInteger(entry[1]) && entry[1] > 0)
      .map(([name, version]) => ({ name, version }))
      .sort((a, b) => a.name.localeCompare(b.name))
    : null;
  return { requests, events, features };
}

export type Json = Record<string, unknown>;

export interface DiagRow { readonly key: string; readonly value: unknown }

/** Valor presentable de una fila del snapshot (`t` del namespace diagnostics: yes/no). */
export function formatSnapshot(t: (key: string) => string, row: DiagRow): string {
  const { key, value } = row;
  if (typeof value === "boolean") return value ? t("yes") : t("no");
  if (key === "progress_percent" && typeof value === "number") return `${value} %`;
  if (key === "confidence" && typeof value === "number") return value >= 0 && value <= 1 ? `${Math.round(value * 100)} %` : String(value);
  return stringifyValue(value);
}
export interface DiagList { readonly key: string; readonly items: readonly string[] }
export interface DiagSplit {
  readonly rows: readonly DiagRow[];
  readonly lists: readonly DiagList[];
  /** Claves no reconocidas, con su valor crudo, para «Detalles tecnicos». */
  readonly unknown: readonly DiagRow[];
}

export function isRecord(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Texto seguro de un valor arbitrario: cadenas tal cual, el resto como JSON compacto. */
export function stringifyValue(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value) ?? String(value);
  } catch {
    return String(value);
  }
}

function hasValue(value: unknown): boolean {
  return !(value === null || value === undefined || value === "");
}

export function splitKeys(
  source: Json | null | undefined,
  scalars: readonly string[],
  lists: readonly string[],
  /** Claves reconocidas que se tratan aparte (p. ej. working_directories) y no son desconocidas. */
  handledElsewhere: readonly string[] = [],
): DiagSplit {
  const data = source ?? {};
  const rows: DiagRow[] = [];
  const listRows: DiagList[] = [];
  const unknown: DiagRow[] = [];
  for (const key of scalars) {
    if (key in data && hasValue(data[key])) rows.push({ key, value: data[key] });
  }
  for (const key of lists) {
    const value = data[key];
    if (Array.isArray(value) && value.length > 0) listRows.push({ key, items: value.map(stringifyValue) });
  }
  const known = new Set<string>([...scalars, ...lists, ...handledElsewhere]);
  for (const [key, value] of Object.entries(data)) {
    if (!known.has(key)) unknown.push({ key, value });
  }
  return { rows, lists: listRows, unknown };
}

export interface WorkingDirectoryView { readonly path: string; readonly role: string; readonly available: boolean }

export function workingDirectories(scope: Json | null | undefined): readonly WorkingDirectoryView[] {
  const raw = scope?.working_directories;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) =>
    isRecord(item) && typeof item.path === "string"
      ? [{ path: item.path, role: typeof item.role === "string" ? item.role : "", available: item.available === true }]
      : []);
}

export type LogKind = "error" | "warn" | "info";

export function logKind(level: string): LogKind {
  if (/^(err|fatal|crit)/i.test(level)) return "error";
  if (/^warn/i.test(level)) return "warn";
  return "info";
}

export function countLogs(logs: readonly { readonly level: string }[]): { readonly warnings: number; readonly errors: number } {
  let warnings = 0;
  let errors = 0;
  for (const line of logs) {
    const kind = logKind(line.level);
    if (kind === "warn") warnings += 1;
    else if (kind === "error") errors += 1;
  }
  return { warnings, errors };
}

export interface CredentialSummary {
  readonly total: number;
  readonly environment: number;
  readonly missing: number;
  /** Credenciales en el almacen, por tipo de almacenamiento. */
  readonly stored: Readonly<Record<string, number>>;
}

export function summarizeCredentials(
  credentials: readonly { readonly source: string; readonly storage: string }[],
): CredentialSummary {
  const stored: Record<string, number> = {};
  let environment = 0;
  let missing = 0;
  for (const credential of credentials) {
    if (credential.source === "environment") environment += 1;
    else if (credential.source === "missing") missing += 1;
    else stored[credential.storage || "other"] = (stored[credential.storage || "other"] ?? 0) + 1;
  }
  return { total: credentials.length, environment, missing, stored };
}
