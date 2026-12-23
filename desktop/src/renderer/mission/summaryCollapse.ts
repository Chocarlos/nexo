// Estado plegado/desplegado del resumen de misión, recordado por conversación.
// Se guarda en localStorage solo como comodidad: si el almacenamiento falla o trae
// basura, el resumen arranca desplegado y la pantalla funciona igual.
import { create } from "zustand";

export const SUMMARY_COLLAPSE_KEY = "nexo.missionSummaryCollapsed";

function load(): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(SUMMARY_COLLAPSE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out: Record<string, boolean> = {};
    for (const [id, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (value === true) out[id] = true;
    }
    return out;
  } catch {
    return {};
  }
}

function save(value: Record<string, boolean>): void {
  try { localStorage.setItem(SUMMARY_COLLAPSE_KEY, JSON.stringify(value)); } catch { /* almacenamiento opcional */ }
}

interface SummaryCollapseState {
  collapsedById: Record<string, boolean>;
  toggle: (conversationId: string) => void;
}

export const useSummaryCollapse = create<SummaryCollapseState>()((set, get) => ({
  collapsedById: load(),
  toggle: (conversationId) => {
    const next = { ...get().collapsedById };
    if (next[conversationId]) delete next[conversationId];
    else next[conversationId] = true;
    save(next);
    set({ collapsedById: next });
  },
}));
