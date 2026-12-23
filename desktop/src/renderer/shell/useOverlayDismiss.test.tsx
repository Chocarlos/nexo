// Punto 8 (pulido): en ventana estrecha, al cerrar el panel de Capas el foco vuelve al
// control que lo abrio (pestaña de la barra de titulo o menu «Paneles»).
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import "../i18n";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { AppShell } from "./AppShell";

const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: `Conv ${id}`, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
});

function seed(width: number): void {
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
  useNexoStore.setState({ sidecarState: "ready", workspace: null });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
  useUiStore.setState({
    route: "conversation", history: ["conversation"], historyIndex: 0, sidebarVisible: true, panelOpen: true, panelTab: "changes",
    viewport: width, sidebarOverlayOpen: false, panelOverlayOpen: false, prefs: { ...DEFAULT_PREFS, firstRunDismissed: true },
  });
  localStorage.clear();
}
const SLOW = { timeout: 5_000 };
const layers = () => screen.queryByRole("region", { name: "Capas del turno" });

async function openLayersFromMenu(): Promise<HTMLElement> {
  const trigger = screen.getByRole("button", { name: "Paneles" });
  trigger.focus();
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  fireEvent.keyUp(trigger, { key: "ArrowDown" });
  const menu = await screen.findByRole("menu", {}, SLOW);
  const item = within(menu).getByRole("menuitemradio", { name: "Capas" });
  item.focus();
  fireEvent.keyDown(item, { key: "Enter" });
  fireEvent.keyUp(item, { key: "Enter" });
  await waitFor(() => expect(layers()).toBeTruthy(), SLOW);
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull(), SLOW);
  // react-aria devuelve el foco al boton del menu al cerrarse este (en un tick posterior).
  await waitFor(() => expect(document.activeElement).toBe(trigger), SLOW);
  return trigger;
}

afterEach(() => { cleanup(); localStorage.clear(); Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1024 }); });

describe("foco al cerrar el panel de Capas superpuesto", { timeout: 20_000 }, () => {
  it("abierto desde el menu «Paneles»: el boton Cerrar devuelve el foco al menu", async () => {
    seed(600);
    render(<AppShell />);
    const trigger = await openLayersFromMenu();
    const close = screen.getByRole("button", { name: "Cerrar el panel" });
    close.focus();
    fireEvent.click(close);
    await waitFor(() => expect(layers()).toBeNull(), SLOW);
    expect(document.activeElement).toBe(trigger);
  });

  it("abierto desde el menu «Paneles»: el clic fuera devuelve el foco al menu", async () => {
    seed(600);
    render(<AppShell />);
    const trigger = await openLayersFromMenu();
    (document.activeElement as HTMLElement | null)?.blur();
    fireEvent.click(screen.getByTestId("shell-scrim"));
    await waitFor(() => expect(layers()).toBeNull(), SLOW);
    expect(document.activeElement).toBe(trigger);
  });

  it("abierto desde el menu «Paneles»: Esc con el foco dentro del panel devuelve el foco al menu", async () => {
    seed(600);
    render(<AppShell />);
    const trigger = await openLayersFromMenu();
    const panel = layers()!;
    panel.focus();
    fireEvent.keyDown(panel, { key: "Escape" });
    await waitFor(() => expect(layers()).toBeNull(), SLOW);
    expect(document.activeElement).toBe(trigger);
  });

  it("abierto desde la pestaña: cerrar devuelve el foco a la pestaña y cambiar de pestaña no lo roba", async () => {
    seed(800);
    render(<AppShell />);
    const tab = screen.getByRole("button", { name: "Capas" });
    tab.focus();
    fireEvent.click(tab);
    await waitFor(() => expect(layers()).toBeTruthy(), SLOW);
    // Montar el panel no le quita el foco a la pestaña.
    expect(document.activeElement).toBe(tab);
    const changes = screen.getByRole("button", { name: "Cambios" });
    changes.focus();
    fireEvent.click(changes);
    await waitFor(() => expect(layers()).toBeNull(), SLOW);
    expect(document.activeElement).toBe(changes);
    // El superpuesto sigue abierto (otra pestaña): al cerrarlo, el foco vuelve a quien lo abrio.
    const close = screen.getByRole("button", { name: "Cerrar el panel" });
    close.focus();
    fireEvent.click(close);
    await waitFor(() => expect(screen.queryByTestId("shell-scrim")).toBeNull(), SLOW);
    expect(document.activeElement).toBe(tab);
  });
});
