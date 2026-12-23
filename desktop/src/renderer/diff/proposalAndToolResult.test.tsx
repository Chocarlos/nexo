// Defectos A2 (el diff de la propuesta desaparece al resolverse la aprobacion), A3 (tool.result
// invisible en la conversacion) y A16 (doble h2 en Cambios).
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import "../i18n";
import type { BridgeEvent } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { ChatStream, ChatStreamView, mergeToolResults } from "../components/ChatStream";
import { ConversationScreen } from "../screens/ConversationScreen";
import { useMissionStore } from "../mission/missionModel";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";

const DIFF = "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1,1 +1,1 @@\n-viejo\n+nuevo\n";
const summary = {
  conversation_id: "a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask" as const,
  reasoning_effort: "medium" as const, model_target_id: "auto", runtime_status: "idle" as const, queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
const apply = (e: BridgeEvent) => act(() => { useNexoStore.getState().applyEvent(e); });

function installBridge(): void {
  const noop = () => undefined;
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { approve: noop, reject: noop, requestStatus: noop };
}

beforeEach(() => {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], pendingApproval: null });
  useMissionStore.setState({ byConversation: {} });
  installBridge();
  apply({ type: "conversation.catalog", conversations: [summary], active_conversation_id: "a" });
  apply({ type: "conversation.history", conversation_id: "a", messages: [] });
  useUiStore.setState({ route: "conversation", history: ["conversation"], historyIndex: 0, panelOpen: true, panelTab: "changes", prefs: { ...DEFAULT_PREFS }, viewport: 1440, sidebarOverlayOpen: false, panelOverlayOpen: false });
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

const propose = () => apply({ type: "approval", conversation_id: "a", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Parche", job_id: "j1", files: ["src/a.ts"], diff: DIFF });

describe("A2: la propuesta de patch se conserva tras resolverse", () => {
  it("mantiene el diff y marca aprobada sin confirmar, sin ofrecer revertir", () => {
    render(<ConversationScreen />);
    propose();
    expect(screen.getByText("Propuesta pendiente de aprobación")).toBeTruthy();
    act(() => { useNexoStore.getState().approveFor("a", "t1", "j1", ""); });
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    apply({ type: "runtime.status", conversation_id: "a", status: "idle" });
    expect(useNexoStore.getState().conversationsById.a.pendingApproval).toBeNull();
    expect(screen.queryByText("Sin cambios que mostrar")).toBeNull();
    expect(screen.getAllByText(/src\/a\.ts/u).length).toBeGreaterThan(0);
    expect(screen.getByText("Propuesta aprobada — aplicación sin confirmar")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /revertir/iu })).toBeNull();
  });

  it("marca la propuesta rechazada y la sustituye cuando llega otra", () => {
    render(<ConversationScreen />);
    propose();
    act(() => { useNexoStore.getState().rejectFor("a", "t1", "j1"); });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    apply({ type: "runtime.status", conversation_id: "a", status: "idle" });
    expect(screen.getByText("Propuesta rechazada")).toBeTruthy();
    apply({ type: "approval", conversation_id: "a", turn_id: "t2", kind: "patch", confirm_strict: false, summary: "Otro", job_id: "j2", files: ["src/b.ts"], diff: DIFF.replaceAll("a.ts", "b.ts") });
    expect(screen.getByText("Propuesta pendiente de aprobación")).toBeTruthy();
    expect(screen.getAllByText(/src\/b\.ts/u).length).toBeGreaterThan(0);
    expect(screen.queryByText("Propuesta rechazada")).toBeNull();
  });

  it("si la aprobación termina en error vuelve a pendiente", () => {
    propose();
    act(() => { useNexoStore.getState().approveFor("a", "t1", "j1", ""); });
    expect(useNexoStore.getState().conversationsById.a.lastPatchProposal?.decision).toBe("approved");
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "error" });
    expect(useNexoStore.getState().conversationsById.a.lastPatchProposal?.decision).toBe("pending");
  });

  it("si la aprobación se cancela vuelve a pendiente mientras el gate sigue abierto", () => {
    propose();
    act(() => { useNexoStore.getState().approveFor("a", "t1", "j1", ""); });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "cancelled" });
    const st = useNexoStore.getState().conversationsById.a;
    expect(st.pendingApproval).not.toBeNull();
    expect(st.lastPatchProposal?.decision).toBe("pending");
  });

  it("si el gate se cierra sin decisión confirmada queda «sin resolver», no pendiente", () => {
    render(<ConversationScreen />);
    propose();
    act(() => { useNexoStore.getState().approveFor("a", "t1", "j1", ""); });
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "error" });
    apply({ type: "runtime.status", conversation_id: "a", status: "failed" });
    expect(useNexoStore.getState().conversationsById.a.pendingApproval).toBeNull();
    expect(screen.getByText("Propuesta sin resolver")).toBeTruthy();
    expect(screen.queryByText("Propuesta pendiente de aprobación")).toBeNull();
    expect(screen.getAllByText(/src\/a\.ts/u).length).toBeGreaterThan(0);
  });
});

describe("A16: un solo título en Cambios", () => {
  it("hay un único h2 «Cambios» y la región sigue nombrada", () => {
    render(<ConversationScreen />);
    expect(screen.getAllByRole("heading", { level: 2, name: "Cambios" })).toHaveLength(1);
    expect(screen.getByRole("region", { name: "Cambios" })).toBeTruthy();
  });
});

describe("A3: tool.result visible en la conversación", () => {
  const toolEvent = (extra: Record<string, unknown> = {}): BridgeEvent => ({ type: "tool.result", conversation_id: "a", id: 7, name: "run_command", result: { status: "ok", output: "hola salida" }, ...extra } as BridgeEvent);

  it("pinta una fila plegable con nombre, estado y salida solo al desplegar", () => {
    render(<ChatStream />);
    apply(toolEvent());
    const row = screen.getByRole("button", { name: /run_command/u });
    expect(row.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("hola salida")).toBeNull();
    fireEvent.click(row);
    expect(row.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("hola salida")).toBeTruthy();
    expect(within(row).getByText("correcto")).toBeTruthy();
  });

  it("muestra estado error y no pinta resultados de la propia UI (search_files)", () => {
    render(<ChatStream />);
    apply(toolEvent({ result: { status: "error", error: "fallo" } }));
    apply({ type: "tool.result", conversation_id: "a", id: 8, name: "search_files", result: { status: "ok", artifacts: { results: [] } } });
    expect(screen.getAllByTestId("tool-result")).toHaveLength(1);
    expect(within(screen.getByRole("button", { name: /run_command/u })).getByText("error")).toBeTruthy();
  });

  it("lo coloca tras su turno si hay turn_id y al final si no", () => {
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t2" });
    apply(toolEvent({ turn_id: "t1" }));
    apply(toolEvent({ id: 9, name: "suelta" }));
    const st = useNexoStore.getState().conversationsById.a;
    const items = mergeToolResults(st.messages as never, st.toolResults ?? []);
    expect(items.map((i) => (i.kind === "tool" ? `tool:${i.entry.name}` : i.kind))).toEqual(["assistant", "tool:run_command", "assistant", "tool:suelta"]);
  });

  it("sin correlación no salta por debajo de mensajes posteriores", () => {
    const at = (id: string, createdAt: number) => ({ kind: "error" as const, id, text: id, createdAt });
    const items = mergeToolResults([at("m1", 10), at("m2", 30)], [{ id: "r", name: "run_command", result: { status: "ok" }, createdAt: 20 }]);
    expect(items.map((i) => i.id)).toEqual(["m1", "tool:r", "m2"]);
  });

  it("traduce el estado «cancelled» del bridge", () => {
    render(<ChatStream />);
    apply(toolEvent({ result: { status: "cancelled", blocked_reason: "cancelled" } }));
    expect(within(screen.getByRole("button", { name: /run_command/u })).getByText("cancelado")).toBeTruthy();
  });

  it("sigue virtualizando con muchos mensajes y filas de herramienta", () => {
    const messages = Array.from({ length: 80 }, (_, i) => ({ kind: "error" as const, id: `e${i}`, text: `m${i}`, createdAt: i }));
    const { container } = render(<ChatStreamView messages={messages} toolResults={[{ id: "x", name: "run_command", result: { status: "ok" }, createdAt: 1 }]} virtualizeThreshold={60} />);
    expect(container.querySelector(".cv-virtual-space")).toBeTruthy();
  });
});
