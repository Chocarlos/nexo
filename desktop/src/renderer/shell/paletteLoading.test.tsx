import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import "../i18n";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { AppShell } from "./AppShell";

afterEach(() => { cleanup(); localStorage.clear(); });

it("el primer Ctrl K acepta el tecleo sin esperar un chunk; Esc devuelve el foco", async () => {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {} });
  useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0, paletteOpen: false, prefs: { ...DEFAULT_PREFS, firstRunDismissed: true } });
  render(<AppShell />);
  const trigger = screen.getByRole("button", { name: "Abrir la paleta de comandos" });
  trigger.focus();
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  const field = screen.getByRole("combobox", { name: "Buscar acciones y conversaciones" }) as HTMLInputElement;
  fireEvent.change(field, { target: { value: "ajustes" } });
  expect(field.value).toBe("ajustes");
  fireEvent.keyDown(field, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Paleta de comandos" })).toBeNull());
  expect(useUiStore.getState().paletteOpen).toBe(false);
  await waitFor(() => expect(document.activeElement).toBe(trigger));
  fireEvent.click(trigger);
  const reopened = screen.getByRole("combobox", { name: "Buscar acciones y conversaciones" }) as HTMLInputElement;
  expect(reopened.value).toBe("");
  await waitFor(() => expect(document.activeElement).toBe(reopened));
});
