// Rastro de fases del ULTIMO turno observado en esta sesion, por conversacion.
// El store principal solo guarda la fase actual del mensaje en streaming y la borra en
// `turn.end`; aqui se acumulan las fases reales (eventos `phase` del bridge) para que la
// pestaña Capas siga mostrando lo que ocurrio cuando el turno termina. No hay historial:
// los turnos restaurados de conversation.history no traen fases y quedan vacios.
import { create } from "zustand";
import type { ConversationId } from "../../shared/protocol";
import { useNexoStore, type ConversationState, type PhaseInfo } from "../store";

export interface PhaseTrail {
  turnId: string;
  phases: readonly PhaseInfo[];
}

export type PhaseTrails = Readonly<Record<ConversationId, PhaseTrail>>;

export const MAX_TRAIL_PHASES = 64;

function samePhase(a: PhaseInfo | undefined, b: PhaseInfo): boolean {
  return !!a && a.stage === b.stage && a.message === b.message && a.iteration === b.iteration;
}

function currentPhase(conversation: ConversationState): { turnId: string; phase: PhaseInfo } | null {
  for (let index = conversation.messages.length - 1; index >= 0; index -= 1) {
    const message = conversation.messages[index];
    if (message.kind !== "assistant") continue;
    return message.phase ? { turnId: message.turnId, phase: message.phase } : null;
  }
  return null;
}

/** Funcion pura: devuelve el mismo objeto si no hay fases nuevas. */
export function nextTrails(trails: PhaseTrails, conversationsById: Readonly<Record<ConversationId, ConversationState>>): PhaseTrails {
  let next: Record<ConversationId, PhaseTrail> | null = null;
  for (const id of Object.keys(trails)) {
    if (!conversationsById[id]) {
      next ??= { ...trails };
      delete next[id];
    }
  }
  for (const [id, conversation] of Object.entries(conversationsById)) {
    const current = currentPhase(conversation);
    if (!current) continue;
    const trail = (next ?? trails)[id];
    if (trail && trail.turnId === current.turnId) {
      if (samePhase(trail.phases[trail.phases.length - 1], current.phase)) continue;
      next ??= { ...trails };
      next[id] = { turnId: trail.turnId, phases: [...trail.phases, current.phase].slice(-MAX_TRAIL_PHASES) };
    } else {
      next ??= { ...trails };
      next[id] = { turnId: current.turnId, phases: [current.phase] };
    }
  }
  return next ?? trails;
}

export const useLayerTrails = create<{ trails: PhaseTrails }>()(() => ({ trails: {} }));

let unsubscribe: (() => void) | null = null;

/** Idempotente: empieza a registrar fases en cuanto se importa la pestaña Capas. */
export function startPhaseTrail(): void {
  if (unsubscribe) return;
  const record = (conversationsById: Readonly<Record<ConversationId, ConversationState>>) => {
    const { trails } = useLayerTrails.getState();
    const next = nextTrails(trails, conversationsById);
    if (next !== trails) useLayerTrails.setState({ trails: next });
  };
  record(useNexoStore.getState().conversationsById);
  unsubscribe = useNexoStore.subscribe((state, previous) => {
    if (state.conversationsById !== previous.conversationsById) record(state.conversationsById);
  });
}

/** Solo para tests. */
export function resetPhaseTrail(): void {
  unsubscribe?.();
  unsubscribe = null;
  useLayerTrails.setState({ trails: {} });
}
