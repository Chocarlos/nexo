import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { FirstRun } from "./FirstRun";
import { installBridge, model, registerModelsText, removeBridge, resetStore, seedConversation } from "./testing";

beforeAll(registerModelsText);
beforeEach(() => {
  resetStore();
  installBridge({ listCredentials: vi.fn() });
});
afterEach(() => {
  cleanup();
  removeBridge();
  setLanguage("es");
});

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;

function openModelStep(onFinish = vi.fn(), onSkip = vi.fn()) {
  render(<FirstRun onFinish={onFinish} onSkip={onSkip} onOpenModels={vi.fn()} />);
  click("Empezar");
  click("Continuar");
  expect(screen.getByRole("heading", { name: "Elige un modelo" })).toBeTruthy();
  return { onFinish, onSkip };
}

function goToProjectFromModel() {
  click("Continuar");
  click("Omitir este paso");
  expect(screen.getByRole("heading", { name: "Abre una carpeta como proyecto" })).toBeTruthy();
}

const STEP_LABELS = ["Motor", "Modelo", "Nube", "Proyecto"];
const stepItem = (label: string) =>
  screen.getByRole("list", { name: "Pasos del asistente" }).querySelectorAll("li")[STEP_LABELS.indexOf(label)]!;

function openProjectStep() {
  seedConversation([model({ target_id: "qwen", display_name: "Qwen local" })]);
  const handlers = openModelStep();
  click("Continuar");
  click("Omitir este paso");
  expect(screen.getByRole("heading", { name: "Abre una carpeta como proyecto" })).toBeTruthy();
  return handlers;
}

describe("A8: completar exige un modelo listo de una conversación real", () => {
  it("sin conversación deja seguir pero no terminar, y distingue saltar de completar", () => {
    const { onFinish, onSkip } = openModelStep();
    const next = button("Continuar");
    // Seguir no bloquea: el paso Nube puede ser justo lo que habilite un modelo.
    expect(next.disabled).toBe(false);
    expect(screen.getByRole("status").textContent).toContain("La configuración sigue incompleta");
    expect(next.getAttribute("aria-describedby")).toBe("fr-model-required");
    fireEvent.click(next);
    expect(screen.getByRole("heading", { name: "Conectar la nube (opcional)" })).toBeTruthy();
    expect(screen.getByText(/no se ha verificado una conversación con un modelo listo/)).toBeTruthy();
    // Pasar por Modelo no lo marca como hecho; Motor (listo) sí.
    expect(stepItem("Modelo").className).not.toContain("is-done");
    expect(stepItem("Motor").className).toContain("is-done");
    click("Omitir este paso");
    const finish = button("Terminar");
    expect(finish.disabled).toBe(true);
    expect(finish.getAttribute("aria-describedby")).toBe("fr-model-required");
    fireEvent.click(finish);
    expect(onFinish).not.toHaveBeenCalled();

    const skip = button("Saltar el asistente");
    expect(skip.disabled).toBe(false);
    expect(document.getElementById(skip.getAttribute("aria-describedby")!)?.textContent)
      .toBe("Saltar el asistente lo cierra sin completar la configuración.");
    fireEvent.click(skip);
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onFinish).not.toHaveBeenCalled();
  });

  it.each([
    { caso: "catálogo vacío", targets: [] },
    { caso: "solo Auto listo", targets: [model({ target_id: "auto", ready: true })] },
    { caso: "modelo bloqueado", targets: [model({ target_id: "qwen", ready: false, blocker: "Servidor detenido" })] },
  ])("no acredita readiness con $caso", ({ targets }) => {
    seedConversation(targets);
    const { onFinish } = openModelStep();
    expect(screen.getByText(/no se ha verificado una conversación con un modelo listo/)).toBeTruthy();
    goToProjectFromModel();
    expect(stepItem("Modelo").className).not.toContain("is-done");
    expect(button("Terminar").disabled).toBe(true);
    click("Terminar");
    expect(onFinish).not.toHaveBeenCalled();
  });

  it("un catálogo recibido con un modelo listo permite terminar, incluso con selección Auto", () => {
    seedConversation([model({ target_id: "auto" })]);
    const { onFinish, onSkip } = openModelStep();
    expect(screen.getByText(/no se ha verificado una conversación con un modelo listo/)).toBeTruthy();
    act(() => useNexoStore.getState().applyEvent({
      type: "model.catalog", conversation_id: "a",
      models: [model({ target_id: "auto" }), model({ target_id: "qwen", ready: true })],
    }));
    expect(screen.queryByText(/no se ha verificado una conversación con un modelo listo/)).toBeNull();
    goToProjectFromModel();
    expect(stepItem("Modelo").className).toContain("is-done");
    expect(button("Terminar").disabled).toBe(false);
    expect(screen.queryByText(/La configuración sigue incompleta/)).toBeNull();
    click("Terminar");
    expect(onFinish).toHaveBeenCalledTimes(1);
    expect(onSkip).not.toHaveBeenCalled();
  });

  it("revalida el catálogo si el modelo deja de estar listo en el último paso", () => {
    const { onFinish, onSkip } = openProjectStep();
    act(() => useNexoStore.getState().applyEvent({
      type: "model.catalog", conversation_id: "a",
      models: [model({ target_id: "qwen", ready: false, blocker: "Servidor detenido" })],
    }));
    const finish = button("Terminar");
    expect(finish.disabled).toBe(true);
    expect(finish.getAttribute("aria-describedby")).toBe("fr-model-required");
    expect(screen.getByText(/La configuración sigue incompleta/)).toBeTruthy();
    fireEvent.click(finish);
    expect(onFinish).not.toHaveBeenCalled();
    click("Saltar el asistente");
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onFinish).not.toHaveBeenCalled();
  });

  it("no termina si la conversación desaparece durante el asistente", () => {
    const { onFinish } = openProjectStep();
    act(() => useNexoStore.getState().applyEvent({
      type: "conversation.catalog", conversations: [], active_conversation_id: null,
    }));
    expect(button("Terminar").disabled).toBe(true);
    click("Terminar");
    expect(onFinish).not.toHaveBeenCalled();
  });

  it.each(["starting", "down", "reconnecting"] as const)("no finaliza con un catálogo antiguo si el motor está %s", (sidecarState) => {
    const { onFinish, onSkip } = openProjectStep();
    act(() => useNexoStore.getState().setSidecarState(sidecarState));
    // El store conserva readiness del último catálogo; no acredita que el motor siga disponible.
    expect(useNexoStore.getState().models.some((target) => target.ready)).toBe(true);
    expect(button("Terminar").disabled).toBe(true);
    expect(button("Terminar").getAttribute("aria-describedby")).toBe("fr-engine-required");
    expect(screen.getByText(/el motor no está listo o el protocolo es incompatible/)).toBeTruthy();
    expect(screen.queryByText(/no se ha verificado una conversación con un modelo listo/)).toBeNull();
    click("Terminar");
    expect(onFinish).not.toHaveBeenCalled();
    click("Saltar el asistente");
    expect(onSkip).toHaveBeenCalledTimes(1);
  });

  it("no finaliza si el protocolo pasa a ser incompatible en el último paso", () => {
    const { onFinish } = openProjectStep();
    act(() => useNexoStore.setState({ protocolOk: false, protocolReported: "9.9" }));
    expect(button("Terminar").disabled).toBe(true);
    expect(screen.getByText(/el motor no está listo o el protocolo es incompatible/)).toBeTruthy();
    click("Terminar");
    expect(onFinish).not.toHaveBeenCalled();
  });

  it("bloquea Continuar desde Modelo cuando el motor cae sin borrar el catálogo", () => {
    seedConversation([model({ target_id: "qwen" })]);
    const { onFinish } = openModelStep();
    act(() => useNexoStore.getState().setSidecarState("down"));
    expect(useNexoStore.getState().models.some((target) => target.ready)).toBe(true);
    expect(button("Continuar").disabled).toBe(true);
    expect(button("Continuar").getAttribute("aria-describedby")).toBe("fr-engine-required");
    click("Continuar");
    expect(screen.getByRole("heading", { name: "Elige un modelo" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Conectar la nube (opcional)" })).toBeNull();
    expect(onFinish).not.toHaveBeenCalled();
  });

  it("no acepta modelos de una proyección sin conversación activa", () => {
    useNexoStore.setState({ models: [model({ target_id: "qwen", ready: true })] });
    const { onFinish } = openModelStep();
    goToProjectFromModel();
    expect(button("Terminar").disabled).toBe(true);
    click("Terminar");
    expect(onFinish).not.toHaveBeenCalled();
  });

  it("explica el estado incompleto y el salto también en inglés", () => {
    setLanguage("en");
    render(<FirstRun onFinish={vi.fn()} onSkip={vi.fn()} onOpenModels={vi.fn()} />);
    click("Get started");
    click("Continue");
    expect(button("Continue").disabled).toBe(false);
    expect(screen.getByRole("status").textContent).toContain("Setup is still incomplete");
    expect(screen.getByText("Skipping the assistant closes it without completing setup.")).toBeTruthy();
  });
});
