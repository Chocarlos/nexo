import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { ConversationScreen } from "../screens/ConversationScreen";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { MissionSummary } from "./MissionView";
import { useMissionStore, type MissionSnapshot } from "./missionModel";
import { SUMMARY_COLLAPSE_KEY, useSummaryCollapse } from "./summaryCollapse";

const mission: MissionSnapshot = {
  conversationId: "a", goal: "Subir la cobertura", status: "running", phase: "build",
  startedAt: new Date().toISOString(), stepsDone: 1, stepLimit: 10, autoApproveSafe: false,
  steps: [{ title: "Medir", state: "done" }],
  tree: [{ title: "Arbol de la mision", state: "running", depth: 0 }],
  approvals: { autoApproved: 0, pending: 0 }, cloudSends: 0, worktree: null,
};

function seed(): void {
  const apply = useNexoStore.getState().applyEvent;
  for (const id of ["a", "b"]) {
    apply({
      type: "conversation.catalog", active_conversation_id: id,
      conversations: ["a", "b"].map((cid) => ({
        conversation_id: cid, title: cid, project_id: null, primary_working_directory: null, permission_mode: "ask",
        reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
        created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
      })),
    });
    apply({ type: "conversation.history", conversation_id: id, messages: [] });
  }
  useNexoStore.setState({ activeConversationId: "a" });
  useUiStore.setState({
    route: "conversation", history: ["conversation"], historyIndex: 0, panelOpen: false, panelTab: "plan",
    prefs: { ...DEFAULT_PREFS }, viewport: 1440, sidebarOverlayOpen: false, panelOverlayOpen: false,
  });
}

beforeEach(() => {
  try { localStorage.clear(); } catch { /* sin almacenamiento */ }
  useSummaryCollapse.setState({ collapsedById: {} });
  useMissionStore.setState({ byConversation: { a: mission, b: { ...mission, conversationId: "b", goal: "Otra misión" } } });
});
afterEach(cleanup);

describe("MissionSummary plegable", () => {
  it("sin onToggleCollapsed no pinta el botón", () => {
    render(<MissionSummary mission={mission} />);
    expect(screen.queryByRole("button", { name: /resumen de la misión/u })).toBeNull();
  });

  it("desplegado: botón con aria-expanded=true y nombre claro, con fases y pasos", () => {
    render(<MissionSummary mission={mission} onToggleCollapsed={() => undefined} />);
    const btn = screen.getByRole("button", { name: "Plegar resumen de la misión" });
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("list", { name: "Fases de la misión" })).toBeTruthy();
    expect(screen.getByText("Medir")).toBeTruthy();
  });

  it("plegado: una línea con objetivo, estado y progreso; sin fases ni pasos", () => {
    render(<MissionSummary mission={mission} collapsed onToggleCollapsed={() => undefined} />);
    const btn = screen.getByRole("button", { name: "Desplegar resumen de la misión" });
    expect(btn.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Subir la cobertura")).toBeTruthy();
    expect(screen.getByText("En curso")).toBeTruthy();
    expect(screen.getByText("Fase 4 de 7")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Fases de la misión" })).toBeNull();
    expect(screen.queryByText("Medir")).toBeNull();
  });
});

describe("estado plegado por conversación", () => {
  it("se recuerda por conversación y se persiste en localStorage", () => {
    seed();
    const view = render(<ConversationScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Plegar resumen de la misión" }));
    expect(screen.getByRole("button", { name: "Desplegar resumen de la misión" }).getAttribute("aria-expanded")).toBe("false");
    expect(JSON.parse(localStorage.getItem(SUMMARY_COLLAPSE_KEY) ?? "{}")).toEqual({ a: true });

    // Otra conversación sigue desplegada.
    act(() => { useNexoStore.setState({ activeConversationId: "b" }); });
    view.rerender(<ConversationScreen />);
    expect(screen.getByRole("button", { name: "Plegar resumen de la misión" }).getAttribute("aria-expanded")).toBe("true");

    // Al volver a la primera sigue plegada.
    act(() => { useNexoStore.setState({ activeConversationId: "a" }); });
    view.rerender(<ConversationScreen />);
    expect(screen.getByRole("button", { name: "Desplegar resumen de la misión" })).toBeTruthy();

    // Desplegar la limpia de la persistencia.
    fireEvent.click(screen.getByRole("button", { name: "Desplegar resumen de la misión" }));
    expect(JSON.parse(localStorage.getItem(SUMMARY_COLLAPSE_KEY) ?? "{}")).toEqual({});
  });

  it("si localStorage falla, plegar sigue funcionando en memoria", () => {
    seed();
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = () => { throw new Error("cuota"); };
    try {
      render(<ConversationScreen />);
      fireEvent.click(screen.getByRole("button", { name: "Plegar resumen de la misión" }));
      expect(screen.getByRole("button", { name: "Desplegar resumen de la misión" })).toBeTruthy();
    } finally {
      Storage.prototype.setItem = original;
    }
  });

  it("el foco vuelve al botón al plegar y al desplegar (no se pierde en body)", () => {
    seed();
    render(<ConversationScreen />);
    const collapse = screen.getByRole("button", { name: "Plegar resumen de la misión" });
    collapse.focus();
    fireEvent.click(collapse);
    const expand = screen.getByRole("button", { name: "Desplegar resumen de la misión" });
    expect(document.activeElement).toBe(expand);
    fireEvent.click(expand);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Plegar resumen de la misión" }));
  });

  it("basura en localStorage: todo arranca desplegado y solo cuenta el valor true", async () => {
    for (const raw of ["{no es json", "[1,2]", "\"texto\"", "null"]) {
      localStorage.setItem(SUMMARY_COLLAPSE_KEY, raw);
      vi.resetModules();
      const fresh = await import("./summaryCollapse");
      expect(fresh.useSummaryCollapse.getState().collapsedById).toEqual({});
    }
    localStorage.setItem(SUMMARY_COLLAPSE_KEY, JSON.stringify({ a: true, b: "true", c: 1, d: false }));
    vi.resetModules();
    const fresh = await import("./summaryCollapse");
    expect(fresh.useSummaryCollapse.getState().collapsedById).toEqual({ a: true });
  });
});
