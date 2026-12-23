// Registro en memoria de las decisiones de aprobacion tomadas en esta sesion, para
// pintar la fila «Aprobaste/Rechazaste …» en la transcripcion despues de decidir.
// El store del runtime no conserva aprobaciones resueltas, y este registro no
// inventa nada: solo recuerda lo que el usuario decidio y el resumen real del evento.
import { create } from "zustand";
import type { ApprovalKind } from "../../shared/protocol";

export interface ApprovalDecisionRecord {
  readonly key: string;
  readonly conversationId: string;
  readonly turnId: string;
  readonly kind: ApprovalKind;
  readonly summary: string;
  readonly decision: "approved" | "rejected";
  readonly at: number;
}

interface ApprovalDecisionState {
  /** Decisiones por `${conversationId}\0${turnId}`, en orden de toma. */
  readonly byTurn: Readonly<Record<string, readonly ApprovalDecisionRecord[]>>;
  record: (decision: ApprovalDecisionRecord) => void;
  clear: () => void;
}

export const turnKey = (conversationId: string, turnId: string): string => `${conversationId}\u0000${turnId}`;

const MAX_RECORDS_PER_TURN = 20;

export const useApprovalDecisions = create<ApprovalDecisionState>((set) => ({
  byTurn: {},
  record: (decision) =>
    set((state) => {
      const key = turnKey(decision.conversationId, decision.turnId);
      const previous = state.byTurn[key] ?? [];
      // Un reintento tras error repite la clave: la ultima decision sustituye a la anterior.
      const next = [...previous.filter((item) => item.key !== decision.key), decision].slice(-MAX_RECORDS_PER_TURN);
      return { byTurn: { ...state.byTurn, [key]: next } };
    }),
  clear: () => set({ byTurn: {} }),
}));

// Instante en que una aprobacion se vio por primera vez (sobrevive a desmontajes
// por virtualizacion; el contador de espera no se reinicia al volver a montar).
const firstSeen = new Map<string, number>();
export function approvalFirstSeen(key: string, now: number = Date.now()): number {
  const existing = firstSeen.get(key);
  if (existing !== undefined) return existing;
  if (firstSeen.size > 200) firstSeen.clear();
  firstSeen.set(key, now);
  return now;
}
