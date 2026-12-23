import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { installBridge, model, removeBridge, resetStore, seedConversation } from "../screens/testing";
import { AppShell } from "./AppShell";

const NAME = "Asistente de primer arranque";
const createConversation = vi.fn();
const originalCreate = useNexoStore.getState().createConversation;
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

beforeEach(() => {
  localStorage.clear();
  setLanguage("es");
  resetStore();
  createConversation.mockReset();
  installBridge({ listCredentials: vi.fn() });
  useNexoStore.setState({ createConversation });
  useUiStore.setState({
    route: "home", history: ["home"], historyIndex: 0, prefs: { ...DEFAULT_PREFS },
    sidebarVisible: true, sidebarOverlayOpen: false, panelOpen: false, panelOverlayOpen: false,
    panelTab: "changes", pendingPrompt: null,
  });
});
afterEach(() => {
  cleanup();
  useNexoStore.setState({ createConversation: originalCreate });
  removeBridge();
  localStorage.clear();
  setLanguage("es");
});

function openWizard() {
  const view = render(<AppShell />);
  act(() => seedConversation([model({ target_id: "qwen" })]));
  return { ...view, dialog: screen.getByRole("dialog", { name: NAME }) };
}

function reachCloud() {
  const view = openWizard();
  click("Empezar");
  click("Continuar");
  click("Continuar");
  expect(within(view.dialog).getByRole("heading", { name: "Conectar la nube (opcional)" })).toBeTruthy();
  return view;
}

describe("A7: el primer arranque es modal en todo el armazón", { timeout: 20_000 }, () => {
  it("hace inert el fondo y contiene Tab y Shift+Tab en el paso Nube", async () => {
    const { container, dialog } = reachCloud();
    const frame = container.querySelector(".shell-frame")!;
    expect(frame.hasAttribute("inert")).toBe(true);
    expect(frame.contains(dialog)).toBe(false);
    // React Aria oculta el fondo a lectores (aria-hidden) en lugar de aria-modal por compatibilidad.
    expect(frame.closest("[aria-hidden='true']")).not.toBeNull();
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    const next = within(dialog).getByRole("button", { name: "Continuar" });
    act(() => next.focus());
    fireEvent.keyDown(next, { key: "Tab" });
    const first = document.activeElement!;
    expect(first).not.toBe(next);
    expect(dialog.contains(first)).toBe(true);
    fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(next);

    const background = frame.querySelector<HTMLButtonElement>("button[aria-label='Ajustes']")!;
    expect(background).toBeTruthy();
    act(() => background.focus());
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
  });

  it("los clics del fondo no navegan ni alteran la barra lateral", () => {
    const { container } = openWizard();
    const frame = container.querySelector(".shell-frame")!;
    fireEvent.click(frame.querySelector("button[aria-label='Ajustes']")!);
    fireEvent.click(frame.querySelector("button[aria-label='Ocultar la barra lateral de conversaciones']")!);
    expect(useUiStore.getState()).toMatchObject({ route: "home", sidebarVisible: true });
    expect(screen.getByRole("dialog", { name: NAME })).toBeTruthy();
  });

  it.each([
    { key: "n", ctrlKey: true },
    { key: "b", ctrlKey: true },
    { key: ",", ctrlKey: true },
    { key: "D", ctrlKey: true, shiftKey: true },
    { key: "L", ctrlKey: true, shiftKey: true },
    { key: "`", code: "Backquote", ctrlKey: true },
    { key: "p", ctrlKey: true },
    { key: "n", metaKey: true },
    { key: "b", metaKey: true },
    { key: ",", metaKey: true },
  ])("bloquea el atajo $key incluso enviado a window o al fondo", (keys) => {
    const { container, dialog } = openWizard();
    act(() => useUiStore.getState().navigate("conversation"));
    const before = useUiStore.getState();
    for (const target of [window, document.body, container.querySelector(".shell-frame")!, within(dialog).getByRole("button", { name: "Empezar" })]) {
      fireEvent.keyDown(target, keys);
    }
    expect(useUiStore.getState()).toMatchObject({
      route: before.route, sidebarVisible: before.sidebarVisible, sidebarOverlayOpen: before.sidebarOverlayOpen,
      panelOpen: before.panelOpen, panelOverlayOpen: before.panelOverlayOpen, panelTab: before.panelTab,
    });
    expect(createConversation).not.toHaveBeenCalled();
  });

  it("Escape y pulsar fuera no completan ni descartan el asistente", () => {
    const { dialog } = openWizard();
    fireEvent.keyDown(within(dialog).getByRole("button", { name: "Empezar" }), { key: "Escape" });
    fireEvent.click(dialog.closest(".scrim")!);
    expect(screen.getByRole("dialog", { name: NAME })).toBeTruthy();
    expect(useUiStore.getState().prefs.firstRunDismissed).toBe(false);
  });

  it("al saltar libera el fondo y reactiva los atajos", () => {
    const { container } = openWizard();
    click("Saltar el asistente");
    expect(screen.queryByRole("dialog", { name: NAME })).toBeNull();
    expect(container.querySelector(".shell-frame")!.hasAttribute("inert")).toBe(false);
    fireEvent.keyDown(window, { key: "n", ctrlKey: true });
    expect(createConversation).toHaveBeenCalledTimes(1);
    expect(useUiStore.getState().route).toBe("conversation");
  });

  it("al saltar en el arranque (sin disparador) el foco pasa al contenido principal, no a <body>", async () => {
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    const { dialog } = openWizard();
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    click("Saltar el asistente");
    await waitFor(() => expect(document.activeElement?.id).toBe("content"));
  });

  it("devuelve el foco al botón que reabre el asistente desde Modelos", async () => {
    useUiStore.setState({ route: "models", history: ["models"], prefs: { ...DEFAULT_PREFS, firstRunDismissed: true } });
    render(<AppShell />);
    // Modelos es una pantalla diferida: el boton aparece cuando llega el trozo.
    const trigger = await screen.findByRole("button", { name: "Asistente de primer uso" });
    act(() => trigger.focus());
    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: NAME });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    click("Saltar el asistente");
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });
});
