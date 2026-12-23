// Canal minimo para escribir texto en el compositor desde fuera (p. ej. las tarjetas de
// mision que ofrecen insertar un comando). Solo inserta: nunca envia. El Composer lo
// consume al montarse y cada vez que llega una peticion nueva.
import { create } from "zustand";

export interface ComposerInsertRequest { readonly id: number; readonly text: string; readonly scope?: string }

export function composerScope(id: string, root?: string | null, project?: string | null): string {
  return JSON.stringify([id, root ?? null, project ?? null]);
}

interface ComposerBusState {
  request: ComposerInsertRequest | null;
  /** Borradores locales de esta sesion; nunca se persisten a disco. */
  drafts: Record<string, string>;
  setDraft: (scope: string, value: string | ((current: string) => string)) => void;
  clearConversation: (id: string) => void;
  /** Pide insertar `text` en el compositor de la conversacion activa (sin enviarlo). */
  insert: (text: string, scope?: string) => void;
  /** Lo llama el Composer al aplicar la peticion; ignora peticiones ya sustituidas. */
  consume: (id: number) => void;
}

let nextId = 1;

export const useComposerBus = create<ComposerBusState>()((set, get) => ({
  request: null,
  drafts: {},
  setDraft: (scope, value) => set((state) => ({ drafts: { ...state.drafts, [scope]: typeof value === "function" ? value(state.drafts[scope] ?? "") : value } })),
  clearConversation: (id) => set((state) => {
    const belongs = (scope: string) => { try { return JSON.parse(scope)?.[0] === id; } catch { return false; } };
    return { drafts: Object.fromEntries(Object.entries(state.drafts).filter(([scope]) => !belongs(scope))),
      request: state.request?.scope && belongs(state.request.scope) ? null : state.request };
  }),
  insert: (text, scope) => { if (text) set({ request: { id: nextId++, text, ...(scope ? { scope } : {}) } }); },
  consume: (id) => { if (get().request?.id === id) set({ request: null }); },
}));

/** Une el texto insertado al ya escrito: vacio -> reemplaza; si no, se anade tras un espacio. */
export function mergeInserted(current: string, inserted: string): string {
  return current.trim() === "" ? inserted : `${current.replace(/\s+$/, "")} ${inserted}`;
}
