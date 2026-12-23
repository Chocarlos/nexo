// Estado de la interfaz (no del runtime): ruta activa con historial atras/adelante,
// panel derecho de la conversacion, filtros de la barra lateral y preferencias de
// apariencia. El estado del runtime vive en store.ts (alimentado por el bridge).
// Las preferencias se guardan en localStorage solo como comodidad local: si el
// almacenamiento falla, la app arranca con los valores por defecto.
import { create } from "zustand";
import { clampWidth, effectiveWidth, parseStoredWidth, type WidthContext } from "./shell/layoutLimits";

export type Route =
  | "home"
  | "conversation"
  | "inbox"
  | "review"
  | "graph"
  | "memory"
  | "library"
  | "observability"
  | "diagnostics"
  | "settings"
  | "account"
  | "models";

export type PanelTab = "changes" | "terminal" | "files" | "plan" | "layers";
export type ThemeMode = "system" | "dark" | "light";
export type Density = "comfortable" | "compact";
export type Accent = "blue" | "indigo" | "teal" | "coral";
export type LanguagePref = "system" | "es" | "en";
export type MotionPref = "system" | "full" | "reduced";
export type SidebarFilter = "all" | "active" | "missions";
/** Tarjeta de Diagnostico que se abre al llegar desde Ajustes (licencia o actualizaciones). */
export type DiagnosticsFocus = "license" | "updates";

export interface Preferences {
  themeMode: ThemeMode;
  density: Density;
  accent: Accent;
  language: LanguagePref;
  motion: MotionPref;
  /** La persona ya vio (saltó o terminó) el asistente de primer arranque. */
  firstRunDismissed: boolean;
  /** Pedir escribir una palabra corta para confirmar el borrado de una conversación (activada por defecto). */
  confirmDeletePhrase: boolean;
}

export interface UiState {
  route: Route;
  history: Route[];
  historyIndex: number;
  /** Preferencia del usuario (persistente): barra lateral visible en ventanas anchas. */
  sidebarVisible: boolean;
  /** Preferencia del usuario (persistente): panel derecho abierto en ventanas anchas. */
  panelOpen: boolean;
  /** Ancho de la ventana en px (lo actualiza AppShell). */
  viewport: number;
  /** Transitorios (no se guardan): barra lateral / panel superpuestos abiertos en ventanas estrechas. */
  sidebarOverlayOpen: boolean;
  panelOverlayOpen: boolean;
  panelTab: PanelTab;
  sidebarFilter: SidebarFilter;
  projectFilter: string | null;
  searchOpen: boolean;
  /** Paleta global de comandos abierta (transitorio, no se guarda). */
  paletteOpen: boolean;
  /** Ancho elegido de la barra lateral en px (persistente); null = el de por defecto. */
  sidebarWidth: number | null;
  /** Ancho elegido del panel derecho en px (persistente); null = automatico. */
  panelWidth: number | null;
  /** Primer mensaje pendiente de una conversacion que se esta creando desde Inicio. */
  pendingPrompt: PendingPrompt | null;
  /** Tarjeta de Diagnostico que debe abrirse al entrar (transitorio, no se guarda). */
  diagnosticsFocus: DiagnosticsFocus | null;
  reviewFocus: { conversationId: string; patchId: string } | null;
  prefs: Preferences;
  navigate: (route: Route) => void;
  /** Va a Diagnostico dejando abierta la tarjeta indicada. */
  openDiagnostics: (focus: DiagnosticsFocus) => void;
  openReviewPatch: (conversationId: string, patchId: string) => void;
  clearDiagnosticsFocus: () => void;
  back: () => void;
  forward: () => void;
  setViewport: (width: number) => void;
  closeOverlays: () => void;
  toggleSidebar: () => void;
  setPanelTab: (tab: PanelTab) => void;
  togglePanel: (open?: boolean) => void;
  setSidebarFilter: (filter: SidebarFilter) => void;
  setProjectFilter: (project: string | null) => void;
  setSearchOpen: (open: boolean) => void;
  setPaletteOpen: (open: boolean) => void;
  /** Fija (o, con null, restablece) el ancho de una columna; se recorta a los limites vigentes. */
  setColumnWidth: (kind: "sidebar" | "panel", width: number | null, persist?: boolean) => void;
  /** Guarda el layout actual (al soltar un separador). */
  persistLayout: () => void;
  setPendingPrompt: (text: string | null, knownIds?: readonly string[]) => void;
  setPref: <K extends keyof Preferences>(key: K, value: Preferences[K]) => void;
}

/**
 * Primer mensaje escrito en Inicio mientras el runtime crea la conversacion.
 * knownIds = conversaciones que ya existian al pedirla: el mensaje solo puede ir a
 * una conversacion NUEVA (nunca a una existente que se active entretanto ni a la
 * activa que restaura el catalogo). createdAt permite caducarlo si la creacion falla.
 */
export interface PendingPrompt { text: string; knownIds: readonly string[]; createdAt: number }
export const PENDING_PROMPT_TTL_MS = 30_000;

/** Por debajo (inclusive) la barra lateral va superpuesta; por debajo de PANEL_OVERLAY_MAX, el panel. */
export const SIDEBAR_OVERLAY_MAX = 900;
export const PANEL_OVERLAY_MAX = 1100;
const sidebarOverlayAt = (width: number): boolean => width <= SIDEBAR_OVERLAY_MAX;
const panelOverlayAt = (width: number): boolean => width <= PANEL_OVERLAY_MAX;

const PREFS_KEY = "nexo.desktop.prefs.v1";
const LAYOUT_KEY = "nexo.desktop.layout.v1";
const HISTORY_LIMIT = 50;

export const DEFAULT_PREFS: Preferences = { themeMode: "system", density: "comfortable", accent: "blue", language: "system", motion: "system", firstRunDismissed: false, confirmDeletePhrase: true };

const THEME_MODES: readonly ThemeMode[] = ["system", "dark", "light"];
const DENSITIES: readonly Density[] = ["comfortable", "compact"];
const ACCENTS: readonly Accent[] = ["blue", "indigo", "teal", "coral"];
const LANGUAGES: readonly LanguagePref[] = ["system", "es", "en"];
const MOTIONS: readonly MotionPref[] = ["system", "full", "reduced"];
const PANEL_TABS: readonly PanelTab[] = ["changes", "terminal", "files", "plan", "layers"];

export function parsePrefs(raw: unknown): Preferences {
  const value = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return {
    themeMode: pick(value.themeMode, THEME_MODES, DEFAULT_PREFS.themeMode),
    density: pick(value.density, DENSITIES, DEFAULT_PREFS.density),
    accent: pick(value.accent, ACCENTS, DEFAULT_PREFS.accent),
    language: pick(value.language, LANGUAGES, DEFAULT_PREFS.language),
    motion: pick(value.motion, MOTIONS, DEFAULT_PREFS.motion),
    firstRunDismissed: value.firstRunDismissed === true,
    // Activada salvo que se haya apagado a proposito: un valor ausente o raro no quita la proteccion.
    confirmDeletePhrase: value.confirmDeletePhrase !== false,
  };
}

interface Layout { sidebarVisible: boolean; panelOpen: boolean; panelTab: PanelTab; sidebarWidth: number | null; panelWidth: number | null }
function parseLayout(raw: unknown): Layout {
  const value = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return {
    sidebarVisible: typeof value.sidebarVisible === "boolean" ? value.sidebarVisible : true,
    panelOpen: typeof value.panelOpen === "boolean" ? value.panelOpen : true,
    panelTab: pick(value.panelTab, PANEL_TABS, "changes"),
    sidebarWidth: parseStoredWidth("sidebar", value.sidebarWidth),
    panelWidth: parseStoredWidth("panel", value.panelWidth),
  };
}

const initialLayout = parseLayout(load(LAYOUT_KEY));

export const useUiStore = create<UiState>()((set, get) => ({
  route: "home",
  history: ["home"],
  historyIndex: 0,
  ...initialLayout,
  viewport: typeof window === "undefined" ? 1440 : window.innerWidth,
  sidebarOverlayOpen: false,
  panelOverlayOpen: false,
  sidebarFilter: "all",
  projectFilter: null,
  searchOpen: false,
  paletteOpen: false,
  pendingPrompt: null,
  diagnosticsFocus: null,
  reviewFocus: null,
  prefs: parsePrefs(load(PREFS_KEY)),
  // Los superpuestos son transitorios: cambiar de pantalla los cierra (tambien evita que un
  // panel fijo quede anclado a la pantalla que entra mientras dura su animacion).
  navigate: (route) => set((state) => {
    if (state.route === route) return state;
    const history = [...state.history.slice(0, state.historyIndex + 1), route].slice(-HISTORY_LIMIT);
    return { route, history, historyIndex: history.length - 1, sidebarOverlayOpen: false, panelOverlayOpen: false,
      reviewFocus: route === "review" ? state.reviewFocus : null };
  }),
  openDiagnostics: (diagnosticsFocus) => {
    set({ diagnosticsFocus });
    get().navigate("diagnostics");
  },
  openReviewPatch: (conversationId, patchId) => {
    set({ reviewFocus: { conversationId, patchId } });
    get().navigate("review");
  },
  clearDiagnosticsFocus: () => set((state) => (state.diagnosticsFocus === null ? state : { diagnosticsFocus: null })),
  back: () => set((state) => state.historyIndex > 0 ? { historyIndex: state.historyIndex - 1, route: state.history[state.historyIndex - 1], sidebarOverlayOpen: false, panelOverlayOpen: false } : state),
  forward: () => set((state) => state.historyIndex < state.history.length - 1 ? { historyIndex: state.historyIndex + 1, route: state.history[state.historyIndex + 1], sidebarOverlayOpen: false, panelOverlayOpen: false } : state),
  setViewport: (width) => set((state) => {
    if (width === state.viewport) return state;
    // Al cambiar de modo (ancho <-> estrecho) los superpuestos arrancan cerrados.
    const changed = sidebarOverlayAt(width) !== sidebarOverlayAt(state.viewport) || panelOverlayAt(width) !== panelOverlayAt(state.viewport);
    return changed ? { viewport: width, sidebarOverlayOpen: false, panelOverlayOpen: false } : { viewport: width };
  }),
  closeOverlays: () => set((state) => (state.sidebarOverlayOpen || state.panelOverlayOpen ? { sidebarOverlayOpen: false, panelOverlayOpen: false } : state)),
  toggleSidebar: () => {
    if (sidebarOverlayAt(get().viewport)) {
      set((state) => ({ sidebarOverlayOpen: !state.sidebarOverlayOpen, panelOverlayOpen: false }));
      return;
    }
    set((state) => ({ sidebarVisible: !state.sidebarVisible }));
    saveLayout(get());
  },
  setPanelTab: (panelTab) => {
    if (panelOverlayAt(get().viewport)) set({ panelTab, panelOverlayOpen: true, sidebarOverlayOpen: false });
    else set({ panelTab, panelOpen: true });
    saveLayout(get());
  },
  togglePanel: (open) => {
    if (panelOverlayAt(get().viewport)) {
      set((state) => { const next = open ?? !state.panelOverlayOpen; return { panelOverlayOpen: next, sidebarOverlayOpen: next ? false : state.sidebarOverlayOpen }; });
      return;
    }
    set((state) => ({ panelOpen: open ?? !state.panelOpen }));
    saveLayout(get());
  },
  setSidebarFilter: (sidebarFilter) => set({ sidebarFilter }),
  setProjectFilter: (projectFilter) => set({ projectFilter }),
  setSearchOpen: (searchOpen) => set({ searchOpen }),
  setPaletteOpen: (paletteOpen) => set((state) => (state.paletteOpen === paletteOpen ? state : { paletteOpen })),
  setColumnWidth: (kind, width, persist = true) => {
    const state = get();
    // Se mide con el resto de columnas como estan ahora: el ajuste nunca aplasta la transcripcion.
    const next = width === null ? null : clampWidth(kind, width, widthContext(state));
    if ((kind === "sidebar" ? state.sidebarWidth : state.panelWidth) === next) return;
    set(kind === "sidebar" ? { sidebarWidth: next } : { panelWidth: next });
    // Durante un arrastre no se escribe en cada movimiento: se guarda al soltar.
    if (persist) saveLayout(get());
  },
  persistLayout: () => saveLayout(get()),
  setPendingPrompt: (text, knownIds = []) => set({ pendingPrompt: text ? { text, knownIds: [...knownIds], createdAt: Date.now() } : null }),
  setPref: (key, value) => {
    set((state) => ({ prefs: parsePrefs({ ...state.prefs, [key]: value }) }));
    save(PREFS_KEY, get().prefs);
  },
}));

/** Barra lateral efectivamente visible: transitoria si va superpuesta, preferencia si no. */
export const selectSidebarShown = (state: UiState): boolean => (sidebarOverlayAt(state.viewport) ? state.sidebarOverlayOpen : state.sidebarVisible);
export const selectPanelShown = (state: UiState): boolean => (panelOverlayAt(state.viewport) ? state.panelOverlayOpen : state.panelOpen);
export const selectSidebarOverlay = (state: UiState): boolean => sidebarOverlayAt(state.viewport);
export const selectPanelOverlay = (state: UiState): boolean => panelOverlayAt(state.viewport);

export const selectCanGoBack = (state: UiState): boolean => state.historyIndex > 0;
export const selectCanGoForward = (state: UiState): boolean => state.historyIndex < state.history.length - 1;

/** Contexto de medida de las columnas (solo cuentan las ancladas, no los cajones superpuestos). */
export function widthContext(state: UiState): WidthContext {
  return {
    viewport: state.viewport,
    sidebarDocked: !sidebarOverlayAt(state.viewport) && state.sidebarVisible,
    panelDocked: !panelOverlayAt(state.viewport) && state.panelOpen,
    sidebarWidth: state.sidebarWidth,
    panelWidth: state.panelWidth,
  };
}
/** Ancho efectivo de la barra lateral anclada (null = el de CSS). Los cajones superpuestos no se redimensionan. */
export const selectSidebarWidth = (state: UiState): number | null => (sidebarOverlayAt(state.viewport) ? null : effectiveWidth("sidebar", widthContext(state)));
export const selectPanelWidth = (state: UiState): number | null => (panelOverlayAt(state.viewport) ? null : effectiveWidth("panel", widthContext(state)));

function saveLayout(state: UiState): void {
  save(LAYOUT_KEY, { sidebarVisible: state.sidebarVisible, panelOpen: state.panelOpen, panelTab: state.panelTab, sidebarWidth: state.sidebarWidth, panelWidth: state.panelWidth });
}
function pick<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return typeof value === "string" && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}
function load(key: string): unknown {
  try { const raw = localStorage.getItem(key); return raw ? JSON.parse(raw) : null; } catch { return null; }
}
function save(key: string, value: unknown): void {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* almacenamiento opcional */ }
}
