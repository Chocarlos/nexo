// Modelo de la mision en curso (Mision.dc.html). Una mision es una conversacion en
// modo autonomo (decision de Carlos). En produccion el store solo se rellena con
// `mission.snapshot` del bridge (feature `missions_view`): proyeccion del AgentMission
// real y de su job de turno, en vivo y via `mission.get`. La escena de __mock.tsx es
// solo para previsualizar. Sin snapshot no se pinta nada.
import { create } from "zustand";
import type { BridgeEvent, ConversationId, MissionProjection } from "../../shared/protocol";

/** Estados reales de un job del runtime (nexo/jobs.py JobStatus). */
export const JOB_STATUSES = [
  "queued",
  "planning",
  "awaiting_approval",
  "awaiting_user_decision",
  "running",
  "validating",
  "repairing",
  "blocked",
  "failed",
  "completed",
  "cancelled",
] as const;
export type JobStatus = (typeof JOB_STATUSES)[number];
/** Estados que pinta la UI: los del job mas dos que solo existen en la proyeccion de mision. */
export type MissionStatus = JobStatus | "partially_completed" | "interrupted";

/** Fases de una mision autonoma, en orden (Mision.dc.html). */
export const MISSION_PHASES = ["explore", "debug", "plan", "build", "validate", "repair", "report"] as const;
export type MissionPhase = (typeof MISSION_PHASES)[number];

export type StepState = "done" | "running" | "pending" | "failed";

export interface MissionStep { title: string; detail?: string; state: StepState }
export interface MissionTreeNode { title: string; detail?: string; state: StepState; depth: number }

export interface MissionSnapshot {
  conversationId: ConversationId;
  goal: string;
  status: MissionStatus;
  phase: MissionPhase;
  startedAt: string;
  stepsDone: number;
  stepLimit: number | null;
  /** null: el runtime no lo informa para esta mision y la UI no lo afirma. */
  autoApproveSafe: boolean | null;
  steps: MissionStep[];
  tree: MissionTreeNode[];
  approvals: { autoApproved: number | null; pending: number };
  cloudSends: number | null;
  worktree: string | null;
  /** Presentes cuando el snapshot viene del bridge (`mission.snapshot`). */
  missionId?: string;
  turnId?: string;
  active?: boolean;
  summary?: string | null;
  blockedReason?: string | null;
}

export type StatusTone = "acc" | "ok" | "warn" | "bad" | "mut";

export function statusTone(status: MissionStatus): StatusTone {
  switch (status) {
    case "completed": return "ok";
    case "failed": return "bad";
    case "awaiting_approval":
    case "awaiting_user_decision":
    case "partially_completed":
    case "blocked": return "warn";
    case "cancelled":
    case "interrupted":
    case "queued": return "mut";
    default: return "acc";
  }
}

/** Activa = el runtime sigue trabajando en ella (muestra el indicador de actividad). */
export function isWorking(status: MissionStatus): boolean {
  return status === "planning" || status === "running" || status === "validating" || status === "repairing";
}

export function isTerminal(status: MissionStatus): boolean {
  return status === "completed" || status === "failed" || status === "cancelled" || status === "partially_completed" || status === "interrupted";
}

/** Progreso 0..1 por fases: las completadas cuentan entero y la actual a medias. */
export function phaseProgress(phase: MissionPhase, status: MissionStatus): number {
  if (status === "completed") return 1;
  const index = MISSION_PHASES.indexOf(phase);
  if (index < 0) return 0;
  return Math.min(1, (index + 0.5) / MISSION_PHASES.length);
}

export function phaseState(candidate: MissionPhase, current: MissionPhase, status: MissionStatus): "done" | "current" | "todo" {
  if (status === "completed") return "done";
  const a = MISSION_PHASES.indexOf(candidate);
  const b = MISSION_PHASES.indexOf(current);
  return a < b ? "done" : a === b ? "current" : "todo";
}

/** Minutos transcurridos desde el inicio (dato medido, no estimado). */
export function elapsedMinutes(startedAt: string, now: number = Date.now()): number | null {
  const start = Date.parse(startedAt);
  if (!Number.isFinite(start) || now < start) return null;
  return Math.floor((now - start) / 60_000);
}

interface MissionStoreState {
  byConversation: Record<ConversationId, MissionSnapshot>;
  upsert: (snapshot: MissionSnapshot) => void;
  clear: (conversationId: ConversationId) => void;
}

export const useMissionStore = create<MissionStoreState>()((set) => ({
  byConversation: {},
  upsert: (snapshot) => set((state) => ({ byConversation: { ...state.byConversation, [snapshot.conversationId]: snapshot } })),
  clear: (conversationId) => set((state) => {
    const next = { ...state.byConversation };
    delete next[conversationId];
    return { byConversation: next };
  }),
}));

/** Estado de la UI desde el estado real del AgentMission (sin inventar uno mas optimista). */
export function missionStatusFrom(status: MissionProjection["status"]): MissionStatus {
  switch (status) {
    case "created": case "understanding": case "planning": case "gathering_context": return "planning";
    case "executing": case "patching": return "running";
    case "validating": return "validating";
    case "repairing": return "repairing";
    default: return status;
  }
}

/** Fase visual desde la fase real; DEBUG explora depurando. */
export function missionPhaseFrom(phase: string, mode: string | null): MissionPhase {
  switch (phase) {
    case "created": case "understanding": case "gathering_context": return mode === "DEBUG" ? "debug" : "explore";
    case "planning": return "plan";
    case "executing": case "patching": return "build";
    case "validating": return "validate";
    case "repairing": return "repair";
    default: return "report";
  }
}

export function fromProjection(conversationId: ConversationId, mission: MissionProjection): MissionSnapshot {
  return {
    conversationId, goal: mission.goal, status: missionStatusFrom(mission.status), phase: missionPhaseFrom(mission.phase, mission.mode),
    startedAt: mission.started_at, stepsDone: mission.steps_done, stepLimit: mission.step_limit, autoApproveSafe: null,
    steps: mission.steps.map((step) => ({ title: step.title, ...(step.detail ? { detail: step.detail } : {}), state: step.state })),
    tree: mission.tree.map((node) => ({ title: node.title, ...(node.detail ? { detail: node.detail } : {}), state: node.state, depth: node.depth })),
    approvals: { autoApproved: mission.approvals_auto, pending: mission.approvals_pending }, cloudSends: mission.cloud_sends, worktree: mission.worktree,
    missionId: mission.mission_id, turnId: mission.turn_id, active: mission.active, summary: mission.summary, blockedReason: mission.blocked_reason,
  };
}

/** Unico escritor de produccion del store: `mission.snapshot` vivo o respuesta de `mission.get`. */
export function applyMissionEvent(event: BridgeEvent): void {
  if (event.type !== "mission.snapshot") return;
  const store = useMissionStore.getState();
  if (event.mission === null) {
    // Solo una respuesta correlada dice "no hay mision"; nunca borra una mision viva.
    const current = store.byConversation[event.conversation_id];
    if (event.id !== undefined && !current?.active) store.clear(event.conversation_id);
    return;
  }
  store.upsert(fromProjection(event.conversation_id, event.mission));
}
