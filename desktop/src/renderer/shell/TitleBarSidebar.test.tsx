import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore, type Route } from "../uiStore";
import { useGlobalShortcuts } from "./AppShell";
import { TitleBar } from "./TitleBar";

const SHOW = "Mostrar la barra lateral de conversaciones";
const HIDE = "Ocultar la barra lateral de conversaciones";
const GLOBAL_ROUTES: readonly Route[] = [
  "settings", "inbox", "models", "review", "library", "memory", "diagnostics", "observability", "graph", "account",
];

function seed(route: Route, viewport = 1440): void {
  useNexoStore.setState({
    activeConversationId: null, conversationsById: {}, conversationOrder: [], models: [], workspace: null,
    sidecarState: "ready", protocolOk: true,
  });
  useUiStore.setState({
    route, history: [route], historyIndex: 0, viewport, sidebarVisible: true, sidebarOverlayOpen: false,
    panelOpen: false, panelOverlayOpen: false, panelTab: "changes", prefs: { ...DEFAULT_PREFS },
  });
}

function WithShortcuts() {
  useGlobalShortcuts();
  return <TitleBar />;
}

beforeEach(() => {
  localStorage.clear();
  setLanguage("es");
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  setLanguage("es");
});

describe("A18: control de la barra lateral de conversaciones", () => {
  it.each(["home", "conversation"] as const)("en %s controla la preferencia ancha y anuncia el estado real", (route) => {
    seed(route);
    render(<TitleBar />);
    const button = screen.getByRole("button", { name: HIDE });
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(button.getAttribute("title")).toBe(`${HIDE} (Ctrl B)`);

    fireEvent.click(button);
    expect(useUiStore.getState().sidebarVisible).toBe(false);
    expect(screen.getByRole("button", { name: SHOW }).getAttribute("aria-pressed")).toBe("false");
    expect(button.getAttribute("title")).toBe(`${SHOW} (Ctrl B)`);

    fireEvent.click(button);
    expect(useUiStore.getState().sidebarVisible).toBe(true);
    expect(screen.getByRole("button", { name: HIDE }).getAttribute("aria-pressed")).toBe("true");
  });

  it.each(GLOBAL_ROUTES)("no ofrece el control en %s, donde no hay barra lateral de conversaciones", (route) => {
    seed(route);
    render(<TitleBar />);
    expect(screen.queryByRole("button", { name: /barra lateral/u })).toBeNull();
  });

  it.each(["home", "conversation"] as const)("en %s estrecho anuncia el superpuesto sin confundirlo con la preferencia", (route) => {
    seed(route, 800);
    render(<TitleBar />);
    const button = screen.getByRole("button", { name: SHOW });
    expect(button.getAttribute("aria-pressed")).toBe("false");

    fireEvent.click(button);
    expect(useUiStore.getState()).toMatchObject({ sidebarOverlayOpen: true, sidebarVisible: true });
    expect(screen.getByRole("button", { name: HIDE }).getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(button);
    expect(useUiStore.getState()).toMatchObject({ sidebarOverlayOpen: false, sidebarVisible: true });
    expect(screen.getByRole("button", { name: SHOW }).getAttribute("aria-pressed")).toBe("false");
  });

  it("retira el control al navegar a Ajustes y conserva el estado al volver", () => {
    seed("home");
    render(<TitleBar />);
    fireEvent.click(screen.getByRole("button", { name: HIDE }));
    act(() => useUiStore.getState().navigate("settings"));
    expect(screen.queryByRole("button", { name: /barra lateral/u })).toBeNull();
    expect(useUiStore.getState().sidebarVisible).toBe(false);
    act(() => useUiStore.getState().navigate("conversation"));
    expect(screen.getByRole("button", { name: SHOW }).getAttribute("aria-pressed")).toBe("false");
  });

  it.each([1440, 800])("Ctrl+B en Ajustes no cambia una barra lateral ajena (%i px)", (viewport) => {
    seed("settings", viewport);
    // Puede quedar un superpuesto abierto de la ruta anterior; el atajo de Ajustes no lo controla.
    useUiStore.setState({ sidebarOverlayOpen: true });
    render(<WithShortcuts />);
    const layoutBefore = localStorage.getItem("nexo.desktop.layout.v1");
    fireEvent.keyDown(window, { key: "b", ctrlKey: true });
    expect(useUiStore.getState()).toMatchObject({ route: "settings", sidebarVisible: true, sidebarOverlayOpen: true });
    expect(localStorage.getItem("nexo.desktop.layout.v1")).toBe(layoutBefore);
  });

  it("describe en inglés la misma barra lateral y su estado", () => {
    seed("home");
    setLanguage("en");
    render(<TitleBar />);
    const button = screen.getByRole("button", { name: "Hide the conversation sidebar" });
    expect(button.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(button);
    expect(screen.getByRole("button", { name: "Show the conversation sidebar" }).getAttribute("aria-pressed")).toBe("false");
  });
});
