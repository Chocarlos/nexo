import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import "../i18n";
import type { BridgeEvent } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { InboxScreen, sourceOf } from "./InboxScreen";

const summary = (conversation_id: string, title: string) => ({
  conversation_id, title, project_id: null, primary_working_directory: null, permission_mode: "ask" as const,
  reasoning_effort: "medium" as const, model_target_id: "auto", runtime_status: "idle" as const, queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

describe("Bandeja de aprobaciones", () => {
  beforeEach(() => {
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {} });
    const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);
    drive({ type: "conversation.catalog", conversations: [summary("a", "Parche A"), summary("b", "Comando B"), summary("c", "Sin nada")], active_conversation_id: null });
    drive({ type: "approval", conversation_id: "a", turn_id: "t1", kind: "patch", confirm_strict: false, summary: "Aplicar parche", files: ["x.py"] });
    drive({ type: "approval", conversation_id: "b", turn_id: "t2", kind: "action", confirm_strict: true, confirmation_token: "git push", summary: "git push" });
  });
  afterEach(cleanup);

  it("clasifica las fuentes reales del bridge", () => {
    expect(sourceOf("patch")).toBe("patch");
    expect(sourceOf("action")).toBe("action");
    expect(sourceOf("plan")).toBe("plan");
    expect(sourceOf("cloud_fallback")).toBe("cloud");
    expect(sourceOf("provider_egress")).toBe("cloud");
  });

  it("lista solo las aprobaciones pendientes de todas las conversaciones y filtra por fuente", () => {
    render(<InboxScreen />);
    expect(screen.getByText("2 pendientes")).toBeTruthy();
    expect(screen.getAllByText("Aplicar parche").length).toBeGreaterThan(0);
    expect(screen.getAllByText("git push").length).toBeGreaterThan(0);
    expect(screen.queryByText("Sin nada")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: /Comandos/u }));
    expect(screen.queryByRole("button", { name: /Aplicar parche/u })).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "Nube" }));
    expect(screen.getByText("No hay aprobaciones pendientes de esta fuente.")).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "MCP" }));
    expect(screen.getByText(/las aprobaciones de herramientas MCP se deciden desde la CLI o la API local/u)).toBeTruthy();
  });

  it("muestra el detalle de la seleccionada sin inventar riesgo", () => {
    render(<InboxScreen />);
    fireEvent.click(screen.getByRole("button", { name: /git push/u }));
    expect(screen.getByRole("heading", { name: "Ejecutar una acción" })).toBeTruthy();
    expect(screen.queryByText(/Riesgo/u)).toBeNull();
    expect(screen.getByRole("button", { name: "Abrir la conversación" })).toBeTruthy();
  });

  it("estado vacio honesto", () => {
    useNexoStore.setState({ conversationOrder: [], conversationsById: {} });
    render(<InboxScreen />);
    expect(screen.getByText(/No hay nada pendiente/u)).toBeTruthy();
  });
});
