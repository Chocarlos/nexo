import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { BridgeEvent } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { ObservabilityScreen } from "./ObservabilityScreen";

const summary = (conversation_id: string, title: string) => ({
  conversation_id, title, project_id: null, primary_working_directory: null, permission_mode: "ask" as const,
  reasoning_effort: "medium" as const, model_target_id: "auto", runtime_status: "idle" as const, queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function kpi(label: string): string {
  const section = document.querySelector(".obs-kpis");
  if (!section) throw new Error("Sección .obs-kpis no encontrada");
  const labelEl = within(section as HTMLElement).getByText(label);
  const card = labelEl.closest(".kpi");
  if (!(card instanceof HTMLElement)) throw new Error(`KPI ${label} no encontrado`);
  return within(card).getByText(/^\d+$/u).textContent ?? "";
}

function mockViewport(height = 600) {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(height);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(800);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
    width: 800, height, top: 0, bottom: height, left: 0, right: 800, x: 0, y: 0, toJSON: () => ({}),
  });
}

describe("Observabilidad", () => {
  beforeEach(() => {
    mockViewport();
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, logs: [], statusSnapshot: null, parallelism: 1 });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("sin datos del bridge muestra ceros y estados vacíos honestos", () => {
    render(<ObservabilityScreen />);
    expect(screen.getByRole("heading", { level: 1, name: "Observabilidad" })).toBeTruthy();
    expect(screen.getByText("Datos en memoria de esta sesión; no representan un historial persistente.")).toBeTruthy();
    for (const label of ["Conversaciones activas", "En cola", "Aprobaciones pendientes", "Actividades recibidas"]) expect(kpi(label)).toBe("0");
    expect(screen.getByText("No hay conversaciones en el catálogo.")).toBeTruthy();
    expect(screen.getByText("No hay actividades recibidas en esta sesión.")).toBeTruthy();
    expect(screen.getByText("No hay logs recibidos en esta sesión.")).toBeTruthy();
    expect(screen.getByText("El runtime todavía no ha enviado el estado de la conversación activa.")).toBeTruthy();
    expect(screen.getAllByText("No disponible todavía")).toHaveLength(3);
  });

  it("los KPI salen de eventos reales del bridge", () => {
    const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);
    drive({ type: "conversation.catalog", conversations: [summary("a", "Uno"), summary("b", "Dos")], active_conversation_id: null });
    drive({ type: "approval", conversation_id: "a", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Aplicar parche", files: ["x.py"] });
    drive({ type: "runtime.status", conversation_id: "b", status: "queued" });
    drive({ type: "activity", conversation_id: "b", kind: "web.search", payload: { query: "q" } });
    render(<ObservabilityScreen />);
    expect(kpi("Conversaciones activas")).toBe("1");
    expect(kpi("En cola")).toBe("1");
    expect(kpi("Aprobaciones pendientes")).toBe("1");
    expect(kpi("Actividades recibidas")).toBe("1");
    expect(screen.queryByText("No hay conversaciones en el catálogo.")).toBeNull();
    expect(screen.getByRole("list", { name: "Ejecuciones actuales" }).getAttribute("tabindex")).toBe("0");
  });

  it("la pantalla real no importa datos de demostración", () => {
    const source = readFileSync(resolve(process.cwd(), "src/renderer/observability/ObservabilityScreen.tsx"), "utf8");
    expect(source).not.toMatch(/from\s+["']\.\/demo/u);
  });

  it("A15: la pill de estado ('Requiere aprobación') y etiquetas largas no invaden la columna destino", () => {
    const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);
    drive({
      type: "conversation.catalog",
      conversations: [
        { ...summary("c-warn", "Conversación con aprobación pendiente"), runtime_status: "awaiting_approval" },
        { ...summary("c-interrupted", "Conversación interrumpida"), runtime_status: "interrupted" },
      ],
      active_conversation_id: null,
    });
    render(<ObservabilityScreen />);

    // Se pintan las etiquetas largas en español
    const pillWarn = screen.getByText("Requiere aprobación");
    expect(pillWarn).toBeTruthy();
    expect(screen.getByText("Interrumpida")).toBeTruthy();

    // El contenedor de estado está encapsulado (.obs-status-cell)
    const statusCell = pillWarn.closest(".obs-status-cell");
    expect(statusCell).toBeTruthy();

    // Las celdas destino muestran "Sin destino conocido" con tooltip y clase .obs-cell
    const destCells = screen.getAllByText("Sin destino conocido");
    expect(destCells.length).toBeGreaterThanOrEqual(1);
    expect(destCells[0].className).toContain("obs-cell");

    // El CSS de la tabla reserva ancho suficiente para estado (al menos 148px) y cuenta con scroll interno
    const css = readFileSync(resolve(process.cwd(), "src/renderer/observability/observability.css"), "utf8");
    expect(css).toMatch(/grid-template-columns:\s*minmax\(\d+px,\s*[^)]+\)\s+minmax\(14[89]px|minmax\(15\dpx/u);
    expect(css).toMatch(/\.obs-exec\s*\{[^}]*overflow-x:\s*auto/u);
    // A 1024 la rejilla pasa a una columna para que la tabla tenga todo el ancho (sin scroll horizontal).
    expect(css).toMatch(/@media\s*\(max-width:\s*1100px\)\s*\{\s*\.obs-grid\s*\{\s*grid-template-columns:\s*1fr/u);
  });

  it("punto 9: cabecera y filas de Ejecuciones comparten un único scroll horizontal; Actividad y Registro no heredan su ancho mínimo", () => {
    const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);
    drive({ type: "conversation.catalog", conversations: [summary("a", "Uno"), summary("b", "Dos")], active_conversation_id: null });
    drive({ type: "log", level: "info", message: "arranque" });
    render(<ObservabilityScreen />);
    const list = screen.getByRole("list", { name: "Ejecuciones actuales" });
    const scroller = list.parentElement;
    // La cabecera es hermana de la lista dentro del mismo contenedor de scroll horizontal.
    expect(scroller?.classList.contains("obs-exec")).toBe(true);
    expect(scroller?.querySelector(":scope > .obs-table-head")).toBeTruthy();
    expect(list.classList.contains("obs-exec-list")).toBe(true);
    expect(list.classList.contains("obs-exec")).toBe(false);
    // Las otras listas virtuales no llevan el ancho mínimo de la tabla.
    expect(screen.getByRole("list", { name: "Logs de esta sesión" }).classList.contains("obs-exec-list")).toBe(false);

    const css = readFileSync(resolve(process.cwd(), "src/renderer/observability/observability.css"), "utf8");
    // La lista solo desplaza en vertical y mide lo mismo que la cabecera; el scroll horizontal es del contenedor.
    expect(css).toMatch(/\.obs-exec-list\s*\{[^}]*overflow-x:\s*hidden[^}]*min-width:\s*520px/u);
    expect(css).toMatch(/@media\s*\(max-width:\s*480px\)[^\n]*\.obs-exec-list\s*\{\s*min-width:\s*360px/u);
    // .obs-virtual (también Actividad y Registro) no impone ancho mínimo.
    expect(css).not.toMatch(/\.obs-virtual\s*\{[^}]*min-width/u);
  });

  it("A19: las filas de Ejecuciones actuales son botones accesibles que activan la conversación y navegan a ella", () => {
    const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);
    drive({
      type: "conversation.catalog",
      conversations: [summary("c1", "Primera tarea"), summary("c2", "Segunda tarea")],
      active_conversation_id: "c1",
    });
    useUiStore.setState({ route: "observability" });

    render(<ObservabilityScreen />);

    // Las filas son botones accesibles: el nombre empieza por la acción y conserva título y estado visibles
    const btn1 = screen.getByRole("button", { name: /^Abrir conversación Primera tarea Inactiva/u });
    const btn2 = screen.getByRole("button", { name: /^Abrir conversación Segunda tarea Inactiva/u });
    expect(btn1).toBeTruthy();
    expect(btn2).toBeTruthy();

    // La conversación activa está marcada con aria-current="true" y clase is-active
    expect(btn1.getAttribute("aria-current")).toBe("true");
    expect(btn1.className).toContain("is-active");
    expect(btn2.getAttribute("aria-current")).toBeNull();

    // Al hacer click en la segunda conversación: activa conversación y navega a conversation
    fireEvent.click(btn2);
    expect(useNexoStore.getState().activeConversationId).toBe("c2");
    expect(useUiStore.getState().route).toBe("conversation");
  });
});
