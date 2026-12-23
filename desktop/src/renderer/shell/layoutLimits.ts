// Limites del layout de la shell (barra lateral y panel derecho redimensionables).
// Funciones puras, sin React ni store, para que uiStore, AppShell y las pruebas
// compartan exactamente las mismas reglas.

/** Ancho del riel de secciones (coincide con `.rail` en shell.css). */
export const RAIL_WIDTH = 56;
/** Ancho de la barra lateral por defecto (coincide con `--nav-w` en theme.css). */
export const SIDEBAR_DEFAULT = 272;
export const SIDEBAR_MIN = 220;
export const SIDEBAR_MAX = 440;
/** Ancho que el panel derecho ocupa hoy sin ajuste manual (flex 1 1 380px, max 500px). */
export const PANEL_AUTO_ESTIMATE = 380;
export const PANEL_MIN = 320;
export const PANEL_MAX = 720;
/** La transcripcion nunca baja de este ancho: el compositor y los mensajes dejarian de ser usables. */
export const MAIN_MIN = 420;
/** Paso del teclado en el separador; con Mayus se multiplica. */
export const KEY_STEP = 16;
export const KEY_STEP_LARGE = 64;

export type SplitterKind = "sidebar" | "panel";

export interface WidthContext {
  /** Ancho de la ventana en px. */
  viewport: number;
  /** Barra lateral visible y anclada (no superpuesta). */
  sidebarDocked: boolean;
  /** Panel visible y anclado (no superpuesto). */
  panelDocked: boolean;
  /** Ancho guardado de la barra lateral (null = el de por defecto). */
  sidebarWidth: number | null;
  /** Ancho guardado del panel (null = el automatico de CSS). */
  panelWidth: number | null;
}

const finite = (value: number): number => (Number.isFinite(value) ? value : 0);

/** Ancho que ocupa cada columna anclada ahora mismo (el panel automatico se estima). */
function occupied(context: WidthContext, except: SplitterKind): number {
  let total = RAIL_WIDTH;
  if (except !== "sidebar" && context.sidebarDocked) total += context.sidebarWidth ?? SIDEBAR_DEFAULT;
  if (except !== "panel" && context.panelDocked) total += context.panelWidth ?? PANEL_AUTO_ESTIMATE;
  return total;
}

/** Limites vigentes [min, max] de un separador segun el espacio disponible. */
export function widthBounds(kind: SplitterKind, context: WidthContext): { min: number; max: number } {
  const hardMin = kind === "sidebar" ? SIDEBAR_MIN : PANEL_MIN;
  const hardMax = kind === "sidebar" ? SIDEBAR_MAX : PANEL_MAX;
  const room = finite(context.viewport) - occupied(context, kind) - MAIN_MIN;
  // Si no cabe ni el minimo, se respeta el minimo: nunca un ancho que rompa el contenido.
  return { min: hardMin, max: Math.max(hardMin, Math.min(hardMax, room)) };
}

export function clampWidth(kind: SplitterKind, value: number, context: WidthContext): number {
  const { min, max } = widthBounds(kind, context);
  const safe = Number.isFinite(value) ? value : min;
  return Math.round(Math.min(max, Math.max(min, safe)));
}

/**
 * Ancho efectivo a aplicar: null si no hay ajuste guardado (manda el CSS). Un ancho
 * guardado se recorta a los limites actuales, asi una ventana mas pequena nunca
 * deja una columna fuera de vista ni aplasta la transcripcion.
 */
export function effectiveWidth(kind: SplitterKind, context: WidthContext): number | null {
  const stored = kind === "sidebar" ? context.sidebarWidth : context.panelWidth;
  return stored === null ? null : clampWidth(kind, stored, context);
}

/** Valor persistido valido o null: descarta basura de localStorage. */
export function parseStoredWidth(kind: SplitterKind, raw: unknown): number | null {
  if (typeof raw !== "number" || !Number.isFinite(raw)) return null;
  const min = kind === "sidebar" ? SIDEBAR_MIN : PANEL_MIN;
  const max = kind === "sidebar" ? SIDEBAR_MAX : PANEL_MAX;
  return raw < min || raw > max ? null : Math.round(raw);
}
