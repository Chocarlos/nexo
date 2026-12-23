import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import "../i18n";
import { i18n } from "../i18n";
import { models as modelsText } from "../i18n/resources/models";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, parsePrefs, useUiStore } from "../uiStore";
import { AppShell } from "./AppShell";

const FIRST_RUN = "Asistente de primer arranque";

function hydrate(conversations: Array<{ id: string }> = [], active: string | null = null): void {
  useNexoStore.getState().applyEvent({
    type: "conversation.catalog",
    active_conversation_id: active,
    conversations: conversations.map(({ id }) => ({
      conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask" as const,
      reasoning_effort: "medium" as const, model_target_id: "auto", runtime_status: "idle" as const, queued_position: null,
      created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
    })),
  });
}

beforeEach(() => {
  i18n.addResourceBundle("es", "models", modelsText.es, true, true);
  i18n.addResourceBundle("en", "models", modelsText.en, true, true);
  void i18n.changeLanguage("es");
  useNexoStore.setState({
    sidecarState: "ready", sidecarReason: null, protocolOk: true, activeConversationId: null, conversationOrder: [],
    conversationsById: {}, conversationTombstones: {}, models: [], credentials: [], catalogHydrated: false,
  });
  useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0, prefs: { ...DEFAULT_PREFS } });
  localStorage.clear();
});
afterEach(cleanup);

describe("catalogHydrated (store)", () => {
  it("es false al inicio, true al recibir conversation.catalog y false al caer o reiniciar el sidecar", () => {
    expect(useNexoStore.getState().catalogHydrated).toBe(false);
    hydrate();
    expect(useNexoStore.getState().catalogHydrated).toBe(true);
    useNexoStore.getState().setSidecarState("down", "caido");
    expect(useNexoStore.getState().catalogHydrated).toBe(false);
    hydrate();
    expect(useNexoStore.getState().catalogHydrated).toBe(true);
    useNexoStore.getState().setSidecarState("reconnecting");
    expect(useNexoStore.getState().catalogHydrated).toBe(false);
    hydrate();
    useNexoStore.getState().setSidecarState("starting");
    expect(useNexoStore.getState().catalogHydrated).toBe(false);
    hydrate();
    useNexoStore.getState().setSidecarState("ready");
    expect(useNexoStore.getState().catalogHydrated).toBe(true);
  });

  it("openCredentials ya no abre un modal: navega a Modelos", () => {
    useNexoStore.getState().openCredentials();
    expect(useUiStore.getState().route).toBe("models");
  });
});

describe("firstRunDismissed (uiStore)", () => {
  it("por defecto es false y parsePrefs es robusto", () => {
    expect(DEFAULT_PREFS.firstRunDismissed).toBe(false);
    expect(parsePrefs(null).firstRunDismissed).toBe(false);
    expect(parsePrefs({ firstRunDismissed: "si" }).firstRunDismissed).toBe(false);
    expect(parsePrefs({ firstRunDismissed: true }).firstRunDismissed).toBe(true);
  });

  it("setPref lo persiste en localStorage", () => {
    useUiStore.getState().setPref("firstRunDismissed", true);
    expect(JSON.parse(localStorage.getItem("nexo.desktop.prefs.v1")!).firstRunDismissed).toBe(true);
  });
});

describe("montaje del asistente en el armazon", () => {
  it("sin hidratar el catalogo no se muestra", () => {
    render(<AppShell />);
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
  });

  it("hidratado, sin conversaciones y sin descarte se muestra a pantalla completa", () => {
    render(<AppShell />);
    act(() => hydrate());
    expect(screen.getByRole("region", { name: FIRST_RUN })).toBeTruthy();
  });

  it("instalacion nueva real: el runtime ya creo desktop-default; se muestra solo tras cargar su historial vacio", () => {
    render(<AppShell />);
    act(() => hydrate([{ id: "desktop-default" }], "desktop-default"));
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
    act(() => { useNexoStore.getState().applyEvent({ type: "conversation.history", conversation_id: "desktop-default", messages: [] }); });
    expect(screen.getByRole("region", { name: FIRST_RUN })).toBeTruthy();
  });

  it("una conversacion con mensajes no muestra el asistente", () => {
    render(<AppShell />);
    act(() => {
      hydrate([{ id: "desktop-default" }], "desktop-default");
      useNexoStore.getState().applyEvent({ type: "conversation.history", conversation_id: "desktop-default", messages: [{ role: "user", content: "hola" }] });
    });
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
  });

  it("con conversaciones no se muestra", () => {
    render(<AppShell />);
    act(() => hydrate([{ id: "a" }]));
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
  });

  it("descartado no se muestra, y Saltar lo descarta y persiste", () => {
    useUiStore.getState().setPref("firstRunDismissed", true);
    const { unmount } = render(<AppShell />);
    act(() => hydrate());
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
    unmount();
    useUiStore.setState({ prefs: { ...DEFAULT_PREFS } });
    useNexoStore.setState({ catalogHydrated: false });

    render(<AppShell />);
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
    act(() => hydrate());
    fireEvent.click(screen.getByRole("button", { name: "Saltar el asistente" }));
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
    expect(useUiStore.getState().prefs.firstRunDismissed).toBe(true);
    expect(JSON.parse(localStorage.getItem("nexo.desktop.prefs.v1")!).firstRunDismissed).toBe(true);
  });

  it("Abrir Modelos cierra el asistente (lo descarta) y navega a la ruta models", () => {
    render(<AppShell />);
    act(() => hydrate());
    fireEvent.click(screen.getByRole("button", { name: "Empezar" }));
    fireEvent.click(screen.getByRole("button", { name: "Continuar" }));
    // El paso Modelo crea una conversacion: el asistente no debe desaparecer a mitad de camino.
    act(() => {
      hydrate([{ id: "a" }], "a");
      useNexoStore.getState().applyEvent({ type: "model.catalog", conversation_id: "a", models: [{ target_id: "m", provider: "ollama", model: "m", display_name: "M", origin: "configured", scope: "local", ready: false, blocker: "sin descargar", capabilities: [] }] });
    });
    expect(screen.getByRole("region", { name: FIRST_RUN })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Abrir Modelos y proveedores" }));
    expect(useUiStore.getState().route).toBe("models");
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
  });

  it("desde Modelos se puede reabrir el asistente aunque este descartado", async () => {
    useUiStore.getState().setPref("firstRunDismissed", true);
    useUiStore.getState().navigate("models");
    render(<AppShell />);
    act(() => hydrate());
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
    // La pantalla de Modelos es diferida: su boton aparece cuando llega el trozo. Con varios archivos de prueba
    // compilando a la vez, importar el trozo tarda mas que el segundo por defecto de findBy.
    fireEvent.click(await screen.findByRole("button", { name: "Asistente de primer uso" }, { timeout: 10_000 }));
    expect(screen.getByRole("region", { name: FIRST_RUN })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Saltar el asistente" }));
    expect(screen.queryByRole("region", { name: FIRST_RUN })).toBeNull();
  });
});
