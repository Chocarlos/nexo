import { describe, expect, it, vi } from "vitest";
import {
  RECENT_LIMIT, buildPaletteItems, filterPaletteItems, groupPaletteItems, normalize, type PaletteContext, type PaletteConversation,
} from "./paletteModel";

// Traductor de prueba: devuelve la clave y las opciones para que las aserciones no dependan del idioma.
const t = (key: string, options?: Record<string, unknown>) => (options ? `${key}${JSON.stringify(options)}` : key);

function context(overrides: Partial<PaletteContext> = {}): PaletteContext {
  return {
    t, hasActiveConversation: true, panelOpen: true, canBack: true, canForward: true, hasCustomLayout: true, conversations: [],
    navigate: vi.fn(), createConversation: vi.fn(), activateConversation: vi.fn(), toggleSidebar: vi.fn(), back: vi.fn(),
    forward: vi.fn(), setPanelTab: vi.fn(), closePanel: vi.fn(), resetLayout: vi.fn(),
    ...overrides,
  };
}
const conv = (id: string, title: string, extra: Partial<PaletteConversation> = {}): PaletteConversation => ({ id, title, project: null, archived: false, ...extra });
const byId = (items: ReturnType<typeof buildPaletteItems>, id: string) => items.find((item) => item.id === id);

describe("paletteModel: acciones", () => {
  it("ofrece navegacion a cada seccion, nueva conversacion, paneles y vista", () => {
    const ids = buildPaletteItems(context()).map((item) => item.id);
    for (const id of ["conversation.new", "go.home", "go.inbox", "go.review", "go.graph", "go.memory", "go.library", "go.observability", "go.models", "go.diagnostics", "go.settings", "go.account", "panel.changes", "panel.terminal", "panel.files", "panel.plan", "panel.layers", "panel.close", "view.sidebar", "view.back", "view.forward", "view.resetLayout"]) {
      expect(ids).toContain(id);
    }
  });

  it("no incluye ninguna accion de aprobacion, escritura ni ejecucion de comandos", () => {
    const labels = buildPaletteItems(context()).map((item) => `${item.id} ${item.keywords.join(" ")}`.toLowerCase());
    expect(labels.some((text) => /approv|aprob|apply|aplicar|write|escrib|exec|shell|comando/.test(text.replace("go.inbox", "")))).toBe(false);
  });

  it("cada accion llama a la accion publica correspondiente", () => {
    const ctx = context({ conversations: [conv("c1", "Mi chat")] });
    const items = buildPaletteItems(ctx);
    byId(items, "conversation.new")?.run();
    expect(ctx.createConversation).toHaveBeenCalledTimes(1);
    expect(ctx.navigate).toHaveBeenLastCalledWith("conversation");
    byId(items, "go.graph")?.run();
    expect(ctx.navigate).toHaveBeenLastCalledWith("graph");
    byId(items, "panel.terminal")?.run();
    expect(ctx.setPanelTab).toHaveBeenCalledWith("terminal");
    byId(items, "view.sidebar")?.run();
    expect(ctx.toggleSidebar).toHaveBeenCalledTimes(1);
    byId(items, "view.back")?.run();
    byId(items, "view.forward")?.run();
    expect(ctx.back).toHaveBeenCalledTimes(1);
    expect(ctx.forward).toHaveBeenCalledTimes(1);
    byId(items, "panel.close")?.run();
    expect(ctx.closePanel).toHaveBeenCalledTimes(1);
    byId(items, "view.resetLayout")?.run();
    expect(ctx.resetLayout).toHaveBeenCalledTimes(1);
    byId(items, "recent.c1")?.run();
    expect(ctx.activateConversation).toHaveBeenCalledWith("c1");
  });

  it("deshabilita con motivo (no oculta) lo que hoy no se puede hacer", () => {
    const items = buildPaletteItems(context({ hasActiveConversation: false, canBack: false, canForward: false, hasCustomLayout: false }));
    expect(byId(items, "panel.changes")?.disabledReason).toBe("palette.reasons.noConversation");
    expect(byId(items, "panel.close")?.disabledReason).toBe("palette.reasons.noConversation");
    expect(byId(items, "view.back")?.disabledReason).toBe("palette.reasons.noBack");
    expect(byId(items, "view.forward")?.disabledReason).toBe("palette.reasons.noForward");
    expect(byId(items, "view.resetLayout")?.disabledReason).toBe("palette.reasons.defaultLayout");
    expect(byId(items, "go.settings")?.disabledReason).toBeUndefined();
    const closed = buildPaletteItems(context({ panelOpen: false }));
    expect(byId(closed, "panel.close")?.disabledReason).toBe("palette.reasons.noPanel");
  });

  it("las conversaciones archivadas no se ofrecen y las recientes tienen tope", () => {
    const many = Array.from({ length: RECENT_LIMIT + 20 }, (_, i) => conv(`c${i}`, `Chat ${i}`));
    const items = buildPaletteItems(context({ conversations: [conv("old", "Vieja", { archived: true }), ...many] }));
    expect(byId(items, "recent.old")).toBeUndefined();
    expect(items.filter((item) => item.group === "recent")).toHaveLength(RECENT_LIMIT);
  });

  it("una conversacion sin titulo usa el texto de respaldo", () => {
    const items = buildPaletteItems(context({ conversations: [conv("x", "   ")] }));
    expect(byId(items, "recent.x")?.label).toContain("palette.untitled");
  });
});

describe("paletteModel: filtro y orden", () => {
  const items = buildPaletteItems(context({
    t: (key, options) => {
      const names: Record<string, string> = {
        "palette.go.review": "Revisión y worktrees", "palette.go.home": "Inicio", "palette.go.settings": "Ajustes",
        "palette.actions.newConversation": "Nueva conversación", "palette.go.memory": "Memoria y conocimiento",
      };
      return names[key] ?? (options ? `${key}${JSON.stringify(options)}` : key);
    },
    conversations: [conv("a", "Informe de seguridad", { project: "nexo" }), conv("b", "Refactor del puerto")],
  }));

  it("normaliza acentos y mayusculas", () => {
    expect(normalize("  REVISIÓN ")).toBe("revision");
    const hits = filterPaletteItems(items, "revision").map((item) => item.id);
    expect(hits[0]).toBe("go.review");
  });

  it("sin consulta devuelve todo en orden canonico", () => {
    expect(filterPaletteItems(items, "  ")).toHaveLength(items.length);
    expect(filterPaletteItems(items, "")[0].id).toBe("conversation.new");
  });

  it("el principio de palabra gana a la coincidencia suelta y la exacta a ambas", () => {
    const ranked = filterPaletteItems(items, "inicio").map((item) => item.id);
    expect(ranked[0]).toBe("go.home");
    const exact = filterPaletteItems(items, "ajustes").map((item) => item.id);
    expect(exact[0]).toBe("go.settings");
  });

  it("busca por palabras clave y por titulo de conversacion y proyecto", () => {
    expect(filterPaletteItems(items, "sidebar").map((i) => i.id)).toContain("view.sidebar");
    expect(filterPaletteItems(items, "seguridad").map((i) => i.id)).toContain("recent.a");
    expect(filterPaletteItems(items, "nexo").map((i) => i.id)).toContain("recent.a");
  });

  it("admite coincidencia por subsecuencia", () => {
    expect(filterPaletteItems(items, "memcon").map((i) => i.id)).toContain("go.memory");
  });

  it("sin coincidencias devuelve vacio", () => {
    expect(filterPaletteItems(items, "zzzzzz")).toEqual([]);
  });

  it("a igual puntuacion las deshabilitadas van despues", () => {
    const make = (id: string, disabledReason?: string) => ({
      id, group: "view" as const, label: "Panel", keywords: [], icon: "x" as const, run: vi.fn(), ...(disabledReason ? { disabledReason } : {}),
    });
    const ranked = filterPaletteItems([make("a", "no"), make("b"), make("c", "no"), make("d")], "panel").map((item) => item.id);
    expect(ranked).toEqual(["b", "d", "a", "c"]);
  });

  it("agrupa: sin consulta en orden de grupos; con consulta manda la mejor coincidencia", () => {
    const grouped = groupPaletteItems(filterPaletteItems(items, ""), "");
    expect(grouped.map((section) => section.group)).toEqual(["conversation", "go", "panel", "view", "recent"]);
    const searched = groupPaletteItems(filterPaletteItems(items, "seguridad"), "seguridad");
    expect(searched[0].group).toBe("recent");
  });
});
