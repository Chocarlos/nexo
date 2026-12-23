import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { ModelsScreen } from "./ModelsScreen";
import { installBridge, model, registerModelsText, removeBridge, resetStore, seedConversation } from "./testing";

const AUTO = model({ target_id: "auto", display_name: "Auto", provider: "nexo" });
const MODELS = [
  AUTO,
  model({ target_id: "qwen", display_name: "Qwen3 Coder" }),
  model({ target_id: "second", display_name: "Segundo" }),
];

const conv = () => useNexoStore.getState().conversationsById.a!;
const apply = (event: Parameters<ReturnType<typeof useNexoStore.getState>["applyEvent"]>[0]) =>
  act(() => { useNexoStore.getState().applyEvent(event); });

beforeAll(registerModelsText);
beforeEach(resetStore);
afterEach(() => {
  cleanup();
  removeBridge();
  setLanguage("es");
});

describe("A9 seleccion pendiente hasta confirmacion", () => {
  beforeEach(() => {
    installBridge({ listCredentials: vi.fn(), setModel: vi.fn(), setEffort: vi.fn(), listModels: vi.fn() });
    seedConversation(MODELS, "qwen");
  });

  it("al elegir no marca En uso: queda pendiente y se confirma solo con model.changed", () => {
    render(<ModelsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Usar Segundo en esta conversación" }));
    expect(conv().summary.model_target_id).toBe("qwen");
    expect(conv().pendingModelId).toBe("second");
    expect(screen.getByText("Pendiente de confirmación")).toBeTruthy();
    expect(screen.getAllByText("En uso")).toHaveLength(1);
    apply({ type: "model.changed", conversation_id: "a", model: MODELS[2]! });
    expect(conv().summary.model_target_id).toBe("second");
    expect(conv().pendingModelId).toBeNull();
  });

  it("un error correlacionado revierte y muestra el rechazo en Modelos", () => {
    render(<ModelsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Usar Segundo en esta conversación" }));
    apply({ type: "error", conversation_id: "a", message: "model.set: ValueError: modelo no disponible" });
    expect(conv().summary.model_target_id).toBe("qwen");
    expect(conv().pendingModelId).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("modelo no disponible");
  });

  it("binding_sync_pending no es rechazo", () => {
    useNexoStore.getState().setModel("a", "second");
    apply({ type: "model.changed", conversation_id: "a", model: MODELS[2]! });
    apply({ type: "error", conversation_id: "a", message: "Setting persistido", code: "binding_sync_pending" });
    expect(conv().modelError).toBeNull();
    expect(conv().summary.model_target_id).toBe("second");
  });

  it("esfuerzo: pendiente hasta effort.changed y rechazo lo revierte", () => {
    useNexoStore.getState().setEffort("a", "high");
    expect(conv().summary.reasoning_effort).toBe("medium");
    expect(conv().pendingEffort).toBe("high");
    apply({ type: "error", conversation_id: "a", message: "effort.set: ValueError: x" });
    expect(conv().pendingEffort).toBeNull();
    expect(conv().effortError).toContain("effort.set");
    useNexoStore.getState().setEffort("a", "high");
    apply({ type: "effort.changed", conversation_id: "a", effort: "high" });
    expect(conv().summary.reasoning_effort).toBe("high");
    expect(conv().pendingEffort).toBeNull();
  });
});

describe("A10 estado del catalogo por conversacion", () => {
  function seedWithoutCatalog() {
    useNexoStore.getState().applyEvent({
      type: "conversation.catalog",
      active_conversation_id: "a",
      conversations: [{
        conversation_id: "a", title: "A", project_id: null, primary_working_directory: null,
        permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto",
        runtime_status: "idle", queued_position: null, created_at: "", updated_at: "", archived_at: null,
      }],
    });
  }

  it("sin catalogo recibido muestra Consultando y nunca Sin modelos configurados", () => {
    const listModels = vi.fn();
    installBridge({ listCredentials: vi.fn(), listModels });
    seedWithoutCatalog();
    render(<ModelsScreen />);
    expect(listModels).toHaveBeenCalledWith("a");
    expect(screen.getAllByText("Consultando catálogo…").length).toBeGreaterThan(0);
    expect(screen.queryByText("Sin modelos configurados")).toBeNull();
    expect(screen.queryByText(/No hay modelos de este proveedor/)).toBeNull();
  });

  it("error de model.list permite reintentar; catalogo vacio recibido si afirma ausencia", () => {
    const listModels = vi.fn();
    installBridge({ listCredentials: vi.fn(), listModels });
    seedWithoutCatalog();
    render(<ModelsScreen />);
    apply({ type: "error", conversation_id: "a", message: "model.list: RuntimeError: x" });
    expect(screen.getAllByRole("alert")[0]!.textContent).toContain("No se pudo consultar");
    fireEvent.click(screen.getAllByRole("button", { name: "Reintentar" })[0]!);
    expect(listModels).toHaveBeenCalledTimes(2);
    apply({ type: "model.catalog", conversation_id: "a", models: [] });
    expect(screen.getByText("El runtime no ha informado de ningún modelo para esta conversación.")).toBeTruthy();
  });
});

describe("A11 control Automatica/Manual", () => {
  it("con target auto en el catalogo permite volver a Automatica via model.set", () => {
    const setModel = vi.fn();
    installBridge({ listCredentials: vi.fn(), setModel, listModels: vi.fn() });
    seedConversation(MODELS, "qwen");
    render(<ModelsScreen />);
    fireEvent.click(screen.getByRole("radio", { name: "Automática" }));
    expect(setModel).toHaveBeenCalledWith("a", "auto");
    expect(conv().summary.model_target_id).toBe("qwen");
  });

  it("sin auto en el catalogo no muestra el control", () => {
    installBridge({ listCredentials: vi.fn(), setModel: vi.fn(), listModels: vi.fn() });
    seedConversation(MODELS.slice(1), "qwen");
    render(<ModelsScreen />);
    expect(screen.queryByRole("radio", { name: "Automática" })).toBeNull();
  });
});

describe("revision Opus: un pendiente nunca queda atascado", () => {
  it("busy del bridge (turno/aprobacion en curso) libera modelo, esfuerzo y catalogo con motivo visible", () => {
    const listModels = vi.fn();
    installBridge({ listCredentials: vi.fn(), setModel: vi.fn(), setEffort: vi.fn(), listModels });
    seedConversation(MODELS, "qwen");
    render(<ModelsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Usar Segundo en esta conversación" }));
    act(() => { useNexoStore.getState().setEffort("a", "high"); });
    apply({ type: "busy", conversation_id: "a" });
    expect(conv().pendingModelId).toBeNull();
    expect(conv().pendingEffort).toBeNull();
    expect(conv().summary.model_target_id).toBe("qwen");
    const alerts = screen.getAllByRole("alert").map((node) => node.textContent ?? "");
    expect(alerts.some((text) => text.includes("cambio de modelo") && text.includes("ocupada"))).toBe(true);
    expect(alerts.some((text) => text.includes("cambio de esfuerzo") && text.includes("ocupada"))).toBe(true);
    // Los botones Usar vuelven a estar disponibles.
    expect((screen.getByRole("button", { name: "Usar Segundo en esta conversación" }) as HTMLButtonElement).disabled).toBe(false);
    // Si pese al busy llega la confirmacion, manda la verdad del bridge.
    apply({ type: "model.changed", conversation_id: "a", model: MODELS[2]! });
    expect(conv().summary.model_target_id).toBe("second");
    expect(conv().modelError).toBeNull();
  });

  it("busy ante model.list deja el catalogo en error reintentable, no en Consultando para siempre", () => {
    installBridge({ listCredentials: vi.fn(), listModels: vi.fn() });
    useNexoStore.getState().applyEvent({
      type: "conversation.catalog",
      active_conversation_id: "a",
      conversations: [{
        conversation_id: "a", title: "A", project_id: null, primary_working_directory: null,
        permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto",
        runtime_status: "running", queued_position: null, created_at: "", updated_at: "", archived_at: null,
      }],
    });
    render(<ModelsScreen />);
    expect(conv().catalogStatus).toBe("loading");
    apply({ type: "busy", conversation_id: "a" });
    expect(conv().catalogStatus).toBe("error");
    expect(screen.queryByText("Consultando catálogo…")).toBeNull();
    expect(screen.getByRole("button", { name: "Reintentar" })).toBeTruthy();
  });

  it("el rechazo de esfuerzo se ve en Modelos aunque el catalogo no traiga auto", () => {
    installBridge({ listCredentials: vi.fn(), setEffort: vi.fn(), listModels: vi.fn() });
    seedConversation(MODELS.slice(1), "qwen");
    render(<ModelsScreen />);
    act(() => { useNexoStore.getState().setEffort("a", "high"); });
    apply({ type: "error", conversation_id: "a", message: "effort.set: ValueError: effort invalido" });
    expect(screen.getByRole("alert").textContent).toContain("effort invalido");
  });
});

describe("revision Opus: intencion Manual por conversacion", () => {
  it("elegir Manual en una conversacion no la arrastra a otra en Automatica", () => {
    installBridge({ listCredentials: vi.fn(), setModel: vi.fn(), listModels: vi.fn(), activateConversation: vi.fn(), requestConversation: vi.fn(), requestStatus: vi.fn(), listCommands: vi.fn() });
    const summary = (id: string) => ({
      conversation_id: id, title: id, project_id: null, primary_working_directory: null,
      permission_mode: "ask" as const, reasoning_effort: "medium" as const, model_target_id: "auto",
      runtime_status: "idle" as const, queued_position: null, created_at: "", updated_at: "", archived_at: null,
    });
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a"), summary("b")] });
    useNexoStore.getState().applyEvent({ type: "model.catalog", conversation_id: "a", models: MODELS });
    useNexoStore.getState().applyEvent({ type: "model.catalog", conversation_id: "b", models: MODELS });
    render(<ModelsScreen />);
    fireEvent.click(screen.getByRole("radio", { name: "Manual" }));
    expect(screen.getByRole("radio", { name: "Manual" }).getAttribute("aria-checked")).toBe("true");
    act(() => { useNexoStore.getState().activateConversation("b"); });
    expect(screen.getByRole("radio", { name: "Automática" }).getAttribute("aria-checked")).toBe("true");
  });
});
