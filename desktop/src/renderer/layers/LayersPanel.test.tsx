import { i18n } from "../i18n";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { LayersPanel } from "./LayersPanel";
import { nextTrails, resetPhaseTrail, startPhaseTrail, useLayerTrails } from "./phaseTrail";

const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", archived_at: null,
});
const apply = (event: BridgeEvent) => act(() => useNexoStore.getState().applyEvent(event));

describe("LayersPanel", () => {
  beforeEach(() => {
    resetPhaseTrail();
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {} });
    startPhaseTrail();
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("c1"), summary("c2")], active_conversation_id: null });
  });
  afterEach(cleanup);

  it("traduce los textos fijos del bridge por codigo estable y conserva el resumen dinamico", async () => {
    render(<LayersPanel conversationId="c1" />);
    apply({ type: "turn.start", conversation_id: "c1", turn_id: "t1" });
    apply({ type: "turn.details", conversation_id: "c1", turn_id: "t1", details: {
      mission_mode: null, context_paths: [], risk_class: null, risk_reason: null, patch_id: null, changed_paths: [], rollback_available: false, diff: null,
      layers: [
        { id: "turn" as const, summary: "Plan del runtime", code: "plan" as const, facts: [] },
        { id: "evidence" as const, summary: "3 resultados de herramientas", code: "tool_results" as const, count: 3, facts: [] },
        { id: "model" as const, summary: "local-model", facts: [] },
      ],
    } });
    expect(screen.getByText("local-model")).toBeTruthy();
    await act(async () => { await i18n.changeLanguage("en"); });
    expect(screen.getByText("Runtime plan")).toBeTruthy();
    expect(screen.getByText("3 tool results")).toBeTruthy();
    expect(screen.queryByText("Plan del runtime")).toBeNull();
    await act(async () => { await i18n.changeLanguage("es"); });
    expect(screen.getByText("Plan del runtime")).toBeTruthy();
  });

  it("muestra contexto y riesgo reales, ignora turnos ajenos y limpia al siguiente turno", () => {
    render(<LayersPanel conversationId="c1" />);
    apply({ type: "turn.start", conversation_id: "c1", turn_id: "t1" });
    const event = { type: "turn.details" as const, conversation_id: "c1", turn_id: "t1", details: {
      mission_mode: "BUILD" as const, context_paths: ["src/app.py"], risk_class: "FILE_WRITE", risk_reason: "local",
      patch_id: null, changed_paths: [], rollback_available: false, diff: null,
      layers: [{ id: "context" as const, summary: "Contexto del runtime", facts: ["src/app.py"] }, { id: "security" as const, summary: "FILE_WRITE", facts: ["Politica local"] }],
    } };
    apply(event);
    expect(screen.getByText("src/app.py")).toBeTruthy();
    expect(screen.getByText("FILE_WRITE")).toBeTruthy();
    expect(screen.getByText("Politica local")).toBeTruthy();
    apply({ ...event, turn_id: "stale", details: { ...event.details, layers: [{ id: "context", summary: "ajeno", facts: [] }] } });
    expect(screen.queryByText("ajeno")).toBeNull();
    apply({ type: "turn.start", conversation_id: "c1", turn_id: "t2" });
    expect(screen.queryByText("src/app.py")).toBeNull();
  });

  it("lists all nine layers and reports missing evidence honestly", () => {
    render(<LayersPanel conversationId="missing" />);
    expect(screen.getByRole("heading", { name: "Capas del turno" })).toBeTruthy();
    expect(screen.getByText("Todavía no se ha observado ningún turno en esta sesión.")).toBeTruthy();
    expect(screen.getAllByText("Sin datos de esta capa.")).toHaveLength(9);
    expect(screen.getByText("Prepass agentic")).toBeTruthy();
    expect(screen.getByText("Evidencia y auditoría")).toBeTruthy();
  });

  it("keeps the real phases of the last turn after turn.end and isolates conversations", () => {
    render(<LayersPanel conversationId="c1" />);
    apply({ type: "turn.start", conversation_id: "c1", turn_id: "t1" });
    apply({ type: "phase", conversation_id: "c1", turn_id: "t1", stage: "interpret", message: "Interpretando tarea...", iteration: 0 });
    apply({ type: "phase", conversation_id: "c1", turn_id: "t1", stage: "gather", message: "Leyendo archivos...", iteration: 0 });
    apply({ type: "token", conversation_id: "c1", turn_id: "t1", draft_seq: 0, text: "hola" });
    apply({ type: "phase", conversation_id: "c1", turn_id: "t1", stage: "model", message: "Generando respuesta con qwen...", iteration: 0 });
    apply({ type: "phase", conversation_id: "c2", turn_id: "x", stage: "validate", message: "otra conversación", iteration: 0 });
    apply({ type: "turn.end", conversation_id: "c1", turn_id: "t1", status: "ok" });
    expect(screen.getByText("Interpretando tarea...")).toBeTruthy();
    expect(screen.getByText("Leyendo archivos...")).toBeTruthy();
    expect(screen.getByText("Generando respuesta con qwen...")).toBeTruthy();
    expect(screen.queryByText("otra conversación")).toBeNull();
    // 9 capas - ciclo, contexto y modelo con datos = 6 vacías.
    expect(screen.getAllByText("Sin datos de esta capa.")).toHaveLength(6);

    apply({ type: "turn.start", conversation_id: "c1", turn_id: "t2" });
    apply({ type: "phase", conversation_id: "c1", turn_id: "t2", stage: "model", message: "Segundo turno", iteration: 0 });
    expect(screen.queryByText("Interpretando tarea...")).toBeNull();
    expect(screen.getByText("Segundo turno")).toBeTruthy();
  });

  it("shows a pending patch approval in security and changes", () => {
    render(<LayersPanel conversationId="c1" />);
    apply({ type: "approval", conversation_id: "c1", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Aplicar", files: ["a.py", "b.py"] });
    expect(screen.getByText("Aprobación pendiente: parche.")).toBeTruthy();
    expect(screen.getByText("Parche propuesto en 2 archivos, pendiente de aprobación.")).toBeTruthy();
  });

  it("nextTrails is pure, dedups repeated phases and drops deleted conversations", () => {
    const conversation = useNexoStore.getState().conversationsById.c1;
    const streaming = { ...conversation, messages: [{ kind: "assistant" as const, id: "m", turnId: "t", draftSeq: 0, draftText: "", finalText: null, status: null, streaming: true, abandoned: false, phase: { stage: "model", message: "m", iteration: 0 }, phases: [{ stage: "model", message: "m", iteration: 0, at: 0 }], startedAt: 0, endedAt: null, createdAt: 0 }] };
    const first = nextTrails({}, { c1: streaming });
    expect(first.c1.phases).toHaveLength(1);
    expect(nextTrails(first, { c1: streaming })).toBe(first);
    expect(nextTrails(first, {})).toEqual({});
    expect(useLayerTrails.getState().trails).toEqual({});
  });

  it("the real panel never imports demo data", () => {
    const source = readFileSync(resolve(process.cwd(), "src/renderer/layers/LayersPanel.tsx"), "utf8");
    expect(source).not.toMatch(/from\s+["']\.\/demo/u);
  });

  it("A6: el panel desplazable es alcanzable y desplazable por teclado con tabIndex=0, región con nombre y foco visible", () => {
    render(<LayersPanel conversationId="c1" />);
    const panel = screen.getByRole("region", { name: "Capas del turno" });
    expect(panel).toBeTruthy();
    expect(panel.getAttribute("tabindex")).toBe("0");
    expect(panel.className).toContain("ly-panel");
    panel.focus();
    expect(document.activeElement).toBe(panel);

    const css = readFileSync(resolve(process.cwd(), "src/renderer/layers/layers.css"), "utf8");
    expect(css).toMatch(/\.ly-panel:focus-visible\s*\{[^}]*outline:\s*2px\s+solid\s+var\(--acc\)/u);
  });
});
