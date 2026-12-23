// Modelo de la paleta global de comandos: lista de acciones REALES de la shell y
// filtrado/orden. Sin React: se prueba con datos. Cada accion llama a una accion
// publica ya existente de uiStore/store; la paleta nunca aprueba ni ejecuta efectos
// del agente (no hay aprobaciones, comandos de shell ni escrituras entre sus acciones).
import type { IconName } from "../../ui/iconPaths";
import type { PanelTab, Route } from "../../uiStore";

export type PaletteGroup = "go" | "conversation" | "panel" | "view" | "recent";

export const GROUP_ORDER: readonly PaletteGroup[] = ["conversation", "go", "panel", "view", "recent"];

export interface PaletteItem {
  id: string;
  group: PaletteGroup;
  label: string;
  /** Texto extra buscable (sinonimos, ruta interna). */
  keywords: readonly string[];
  icon: IconName;
  /** Atajo ya existente de la accion, solo informativo. */
  shortcut?: string;
  /** Si existe, la accion se muestra deshabilitada con este motivo (nunca se oculta sin explicar). */
  disabledReason?: string;
  run: () => void;
}

export type Translate = (key: string, options?: Record<string, unknown>) => string;

export interface PaletteConversation {
  id: string;
  title: string;
  project: string | null;
  archived: boolean;
}

export interface PaletteContext {
  t: Translate;
  /** Hay una conversacion activa (habilita las acciones de panel). */
  hasActiveConversation: boolean;
  /** El panel lateral esta abierto ahora mismo. */
  panelOpen: boolean;
  canBack: boolean;
  canForward: boolean;
  /** Alguna columna tiene un ancho distinto al de por defecto. */
  hasCustomLayout: boolean;
  conversations: readonly PaletteConversation[];
  navigate: (route: Route) => void;
  createConversation: () => void;
  activateConversation: (conversationId: string) => void;
  toggleSidebar: () => void;
  back: () => void;
  forward: () => void;
  setPanelTab: (tab: PanelTab) => void;
  closePanel: () => void;
  resetLayout: () => void;
}

const GO_ROUTES: ReadonlyArray<{ route: Route; icon: IconName; shortcut?: string }> = [
  { route: "home", icon: "home" },
  { route: "inbox", icon: "inbox" },
  { route: "review", icon: "branch" },
  { route: "graph", icon: "graph" },
  { route: "memory", icon: "brain" },
  { route: "library", icon: "library" },
  { route: "observability", icon: "activity" },
  { route: "models", icon: "cpu" },
  { route: "diagnostics", icon: "shieldOk" },
  { route: "settings", icon: "sliders", shortcut: "Ctrl ," },
  { route: "account", icon: "users" },
];

const PANEL_TABS: ReadonlyArray<{ tab: PanelTab; icon: IconName; shortcut?: string }> = [
  { tab: "changes", icon: "diff", shortcut: "Ctrl Shift D" },
  { tab: "terminal", icon: "terminal", shortcut: "Ctrl `" },
  { tab: "files", icon: "folder", shortcut: "Ctrl P" },
  { tab: "plan", icon: "plan" },
  { tab: "layers", icon: "layers", shortcut: "Ctrl Shift L" },
];

/** Maximo de conversaciones recientes que entran en la lista (la busqueda las recorre todas). */
export const RECENT_LIMIT = 50;

export function buildPaletteItems(ctx: PaletteContext): PaletteItem[] {
  const { t } = ctx;
  const items: PaletteItem[] = [];
  const noConversation = t("palette.reasons.noConversation");

  items.push({
    id: "conversation.new",
    group: "conversation",
    label: t("palette.actions.newConversation"),
    keywords: ["nueva", "new", "chat", "crear"],
    icon: "plus",
    shortcut: "Ctrl N",
    run: () => { ctx.createConversation(); ctx.navigate("conversation"); },
  });

  for (const { route, icon, shortcut } of GO_ROUTES) {
    items.push({
      id: `go.${route}`,
      group: "go",
      label: t(`palette.go.${route}`),
      keywords: [route],
      icon,
      ...(shortcut ? { shortcut } : {}),
      run: () => ctx.navigate(route),
    });
  }

  for (const { tab, icon, shortcut } of PANEL_TABS) {
    items.push({
      id: `panel.${tab}`,
      group: "panel",
      label: t("palette.actions.panel", { name: t(`panel.${tab}`) }),
      keywords: [tab, "panel"],
      icon,
      ...(shortcut ? { shortcut } : {}),
      ...(ctx.hasActiveConversation ? {} : { disabledReason: noConversation }),
      run: () => { ctx.navigate("conversation"); ctx.setPanelTab(tab); },
    });
  }
  items.push({
    id: "panel.close",
    group: "panel",
    label: t("palette.actions.closePanel"),
    keywords: ["cerrar", "close", "panel"],
    icon: "x",
    ...(ctx.hasActiveConversation && ctx.panelOpen ? {} : { disabledReason: ctx.hasActiveConversation ? t("palette.reasons.noPanel") : noConversation }),
    run: ctx.closePanel,
  });

  items.push({
    id: "view.sidebar",
    group: "view",
    label: t("palette.actions.toggleSidebar"),
    keywords: ["sidebar", "barra", "lateral", "conversaciones"],
    icon: "sidebar",
    shortcut: "Ctrl B",
    run: ctx.toggleSidebar,
  });
  items.push({
    id: "view.back",
    group: "view",
    label: t("palette.actions.back"),
    keywords: ["atras", "back", "volver"],
    icon: "chevL",
    ...(ctx.canBack ? {} : { disabledReason: t("palette.reasons.noBack") }),
    run: ctx.back,
  });
  items.push({
    id: "view.forward",
    group: "view",
    label: t("palette.actions.forward"),
    keywords: ["adelante", "forward", "siguiente"],
    icon: "chevR",
    ...(ctx.canForward ? {} : { disabledReason: t("palette.reasons.noForward") }),
    run: ctx.forward,
  });
  items.push({
    id: "view.resetLayout",
    group: "view",
    label: t("palette.actions.resetLayout"),
    keywords: ["ancho", "width", "columnas", "separador", "restablecer", "reset"],
    icon: "refresh",
    ...(ctx.hasCustomLayout ? {} : { disabledReason: t("palette.reasons.defaultLayout") }),
    run: ctx.resetLayout,
  });

  for (const conversation of ctx.conversations) {
    if (conversation.archived) continue;
    const title = conversation.title.trim() || t("palette.untitled");
    items.push({
      id: `recent.${conversation.id}`,
      group: "recent",
      label: t("palette.openConversation", { title }),
      keywords: [title, conversation.project ?? ""],
      icon: "chat",
      run: () => { ctx.navigate("conversation"); ctx.activateConversation(conversation.id); },
    });
    if (items.filter((item) => item.group === "recent").length >= RECENT_LIMIT) break;
  }
  return items;
}

/** Minusculas sin diacriticos: «Revisión» coincide con «revision». */
export function normalize(text: string): string {
  return text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLocaleLowerCase("es").trim();
}

function subsequenceScore(needle: string, haystack: string): number | null {
  let cursor = 0;
  let gaps = 0;
  for (const character of needle) {
    const found = haystack.indexOf(character, cursor);
    if (found < 0) return null;
    gaps += found - cursor;
    cursor = found + 1;
  }
  return Math.max(1, 30 - gaps);
}

function scoreItem(item: PaletteItem, needle: string): number | null {
  const label = normalize(item.label);
  if (label === needle) return 100;
  if (label.startsWith(needle)) return 90 - Math.min(20, label.length - needle.length);
  const wordStart = label.split(/\s+/).some((word) => word.startsWith(needle));
  if (wordStart) return 75;
  const at = label.indexOf(needle);
  if (at >= 0) return 60 - Math.min(20, at);
  const extra = normalize(item.keywords.join(" "));
  if (extra.includes(needle)) return 45;
  return subsequenceScore(needle, `${label} ${extra}`);
}

/**
 * Filtra y ordena: con consulta, por puntuacion (las deshabilitadas al final de su
 * empate); sin consulta, el orden canonico. Estable ante empates.
 */
export function filterPaletteItems(items: readonly PaletteItem[], query: string): PaletteItem[] {
  const needle = normalize(query);
  if (!needle) return [...items];
  const ranked: Array<{ item: PaletteItem; score: number; order: number }> = [];
  items.forEach((item, order) => {
    const score = scoreItem(item, needle);
    if (score !== null) ranked.push({ item, score, order });
  });
  ranked.sort((a, b) => b.score - a.score || Number(Boolean(a.item.disabledReason)) - Number(Boolean(b.item.disabledReason)) || a.order - b.order);
  return ranked.map(({ item }) => item);
}

export interface PaletteSection { group: PaletteGroup; items: PaletteItem[] }

/** Agrupa conservando el orden de aparicion: con consulta, manda la mejor coincidencia de cada grupo. */
export function groupPaletteItems(items: readonly PaletteItem[], query: string): PaletteSection[] {
  const sections: PaletteSection[] = [];
  for (const item of items) {
    const found = sections.find((section) => section.group === item.group);
    if (found) found.items.push(item);
    else sections.push({ group: item.group, items: [item] });
  }
  if (!normalize(query)) sections.sort((a, b) => GROUP_ORDER.indexOf(a.group) - GROUP_ORDER.indexOf(b.group));
  return sections;
}
