import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MissionProjection } from "../../shared/protocol";
import { isMissionProjection } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { ConversationScreen } from "../screens/ConversationScreen";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { applyMissionEvent, fromProjection, missionPhaseFrom, missionStatusFrom, useMissionStore } from "./missionModel";

const projection = (over: Partial<MissionProjection> = {}): MissionProjection => ({
  mission_id: "mission_0123456789ab", turn_id: "t3", job_id: "job_aaaaaaaaaaaa", goal: "Arreglar pagos", status: "executing", phase: "executing",
  mode: "AUTONOMOUS", active: true, started_at: "2026-10-22T10:00:00Z", updated_at: "2026-10-22T10:01:00Z",
  steps: [{ title: "Leer el modulo", detail: null, state: "done" }, { title: "Aplicar parche", detail: "app.py", state: "running" }],
  steps_done: 1, step_limit: null, tree: [{ title: "job_aaaaaaaa", detail: "mission", state: "running", depth: 0 }],
  approvals_pending: 0, approvals_auto: null, cloud_sends: null, files_modified: ["app.py"], tests_run: [], worktree: null,
  summary: null, blocked_reason: null, ...over,
});

describe("proyeccion de mision en el renderer", () => {
  beforeEach(() => { setLanguage("es"); useMissionStore.setState({ byConversation: {} }); });
  afterEach(cleanup);

  it("traduce estados y fases reales sin inventar un estado mas optimista", () => {
    expect(missionStatusFrom("gathering_context")).toBe("planning");
    expect(missionStatusFrom("patching")).toBe("running");
    expect(missionStatusFrom("partially_completed")).toBe("partially_completed");
    expect(missionStatusFrom("interrupted")).toBe("interrupted");
    expect(missionPhaseFrom("understanding", "DEBUG")).toBe("debug");
    expect(missionPhaseFrom("understanding", "BUILD")).toBe("explore");
    expect(missionPhaseFrom("completed", null)).toBe("report");
    const snapshot = fromProjection("a", projection());
    expect(snapshot).toMatchObject({ status: "running", phase: "build", autoApproveSafe: null, cloudSends: null, approvals: { autoApproved: null, pending: 0 }, turnId: "t3", active: true });
    expect(snapshot.steps[1]).toEqual({ title: "Aplicar parche", detail: "app.py", state: "running" });
  });

  it("el escritor del store acepta vivo y correlado; un null correlado no borra una mision viva", () => {
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection() });
    expect(useMissionStore.getState().byConversation.a?.missionId).toBe("mission_0123456789ab");
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", id: "req", mission: null });
    expect(useMissionStore.getState().byConversation.a).toBeDefined();
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection({ active: false, status: "completed", phase: "completed", summary: "Listo" }) });
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: null });
    expect(useMissionStore.getState().byConversation.a?.status).toBe("completed");
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", id: "req", mission: null });
    expect(useMissionStore.getState().byConversation.a).toBeUndefined();
  });

  it("el validador rechaza ids, estados y topes fuera de contrato", () => {
    expect(isMissionProjection(projection())).toBe(true);
    expect(isMissionProjection(projection({ mission_id: "../x" }))).toBe(false);
    expect(isMissionProjection(projection({ status: "running" as never }))).toBe(false);
    expect(isMissionProjection(projection({ steps: Array.from({ length: 51 }, () => projection().steps[0]) }))).toBe(false);
    expect(isMissionProjection(projection({ tree: [{ ...projection().tree[0], depth: 9 }] }))).toBe(false);
    expect(isMissionProjection(projection({ cloud_sends: -1 }))).toBe(false);
  });
});

describe("resumen de mision en la conversacion", () => {
  const cancel = vi.fn();
  beforeEach(() => {
    setLanguage("es"); cancel.mockClear();
    useMissionStore.setState({ byConversation: {} });
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, commands: [] });
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [{
      conversation_id: "a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
      model_target_id: "auto", runtime_status: "running", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null }] });
    useUiStore.setState({ route: "conversation", history: ["conversation"], historyIndex: 0, panelOpen: false, prefs: { ...DEFAULT_PREFS }, viewport: 1440 });
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { cancel, onEvent: () => () => {}, onSidecarState: () => () => {} };
  });
  afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

  it("Detener cancela el turno vivo de la mision; sin turno vivo no se ofrece", () => {
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection() });
    const { unmount } = render(<ConversationScreen />);
    expect(screen.getByText("En curso")).toBeTruthy();
    expect(screen.queryByText(/autoaprueba|pregunta antes/u)).toBeNull(); // el runtime no lo informa
    fireEvent.click(screen.getByRole("button", { name: "Detener" }));
    expect(cancel).toHaveBeenCalledWith("a", "t3");
    unmount();
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection({ active: false, status: "interrupted", phase: "executing" }) });
    render(<ConversationScreen />);
    expect(screen.getByText("Interrumpida")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Detener" })).toBeNull();
  });

  it("muestra el motivo de bloqueo y el resumen final reales", () => {
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection({ active: false, status: "blocked", phase: "blocked", blocked_reason: "Falta aprobar el parche" }) });
    const { unmount } = render(<ConversationScreen />);
    expect(screen.getByText("Motivo: Falta aprobar el parche")).toBeTruthy();
    unmount();
    applyMissionEvent({ type: "mission.snapshot", conversation_id: "a", mission: projection({ active: false, status: "completed", phase: "completed", summary: "Pagos corregidos" }) });
    render(<ConversationScreen />);
    expect(screen.getByText("Pagos corregidos")).toBeTruthy();
  });
});
