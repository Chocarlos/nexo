import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_PREFS, parsePrefs, selectCanGoBack, selectCanGoForward, useUiStore } from "./uiStore";

const reset = () => useUiStore.setState({ route: "home", history: ["home"], historyIndex: 0, pendingPrompt: null, prefs: { ...DEFAULT_PREFS } });

describe("uiStore: historial y preferencias", () => {
  beforeEach(reset);
  afterEach(() => vi.restoreAllMocks());

  it("atras/adelante recorren el historial y una navegacion nueva corta la rama de adelante", () => {
    const ui = useUiStore.getState();
    ui.navigate("inbox"); ui.navigate("settings");
    useUiStore.getState().back();
    expect(useUiStore.getState().route).toBe("inbox");
    expect(selectCanGoForward(useUiStore.getState())).toBe(true);
    useUiStore.getState().navigate("graph");
    expect(useUiStore.getState().history).toEqual(["home", "inbox", "graph"]);
    expect(selectCanGoForward(useUiStore.getState())).toBe(false);
    useUiStore.getState().back(); useUiStore.getState().back(); useUiStore.getState().back();
    expect(useUiStore.getState().route).toBe("home");
    expect(selectCanGoBack(useUiStore.getState())).toBe(false);
    useUiStore.getState().forward();
    expect(useUiStore.getState().route).toBe("inbox");
  });

  it("navegar a la ruta actual no duplica entradas y el historial tiene tope", () => {
    useUiStore.getState().navigate("home");
    expect(useUiStore.getState().history).toEqual(["home"]);
    for (let i = 0; i < 60; i += 1) useUiStore.getState().navigate(i % 2 ? "inbox" : "settings");
    const { history, historyIndex } = useUiStore.getState();
    expect(history.length).toBe(50);
    expect(historyIndex).toBe(49);
  });

  it("parsePrefs descarta valores desconocidos o de tipo incorrecto", () => {
    expect(parsePrefs(null)).toEqual(DEFAULT_PREFS);
    expect(parsePrefs({ themeMode: "neon", density: 3, accent: "teal", language: "en", motion: "reduced" }))
      .toEqual({ ...DEFAULT_PREFS, accent: "teal", language: "en", motion: "reduced" });
  });

  it("la palabra de confirmacion del borrado esta activada por defecto y solo se apaga a proposito", () => {
    expect(DEFAULT_PREFS.confirmDeletePhrase).toBe(true);
    // Un valor ausente, raro o de otro tipo nunca quita la proteccion; solo `false` la apaga.
    for (const value of [undefined, null, 0, "no", "false", []]) {
      expect(parsePrefs({ confirmDeletePhrase: value }).confirmDeletePhrase).toBe(true);
    }
    expect(parsePrefs({ confirmDeletePhrase: false }).confirmDeletePhrase).toBe(false);
    expect(parsePrefs({ confirmDeletePhrase: true }).confirmDeletePhrase).toBe(true);
  });

  it("apagar y volver a encender la palabra de borrado se guarda y se recupera al arrancar", async () => {
    useUiStore.getState().setPref("confirmDeletePhrase", false);
    expect(useUiStore.getState().prefs.confirmDeletePhrase).toBe(false);
    expect(JSON.parse(localStorage.getItem("nexo.desktop.prefs.v1") ?? "{}").confirmDeletePhrase).toBe(false);
    vi.resetModules();
    const restarted = await import("./uiStore");
    expect(restarted.useUiStore.getState().prefs.confirmDeletePhrase).toBe(false);
    restarted.useUiStore.getState().setPref("confirmDeletePhrase", true);
    expect(JSON.parse(localStorage.getItem("nexo.desktop.prefs.v1") ?? "{}").confirmDeletePhrase).toBe(true);
    localStorage.removeItem("nexo.desktop.prefs.v1");
  });

  it("openDiagnostics navega y deja anotada la tarjeta a abrir; el foco se suelta sin tocar la ruta", () => {
    useUiStore.getState().navigate("settings");
    useUiStore.getState().openDiagnostics("updates");
    expect(useUiStore.getState().route).toBe("diagnostics");
    expect(useUiStore.getState().diagnosticsFocus).toBe("updates");
    useUiStore.getState().clearDiagnosticsFocus();
    expect(useUiStore.getState().diagnosticsFocus).toBeNull();
    expect(useUiStore.getState().route).toBe("diagnostics");
    useUiStore.setState({ diagnosticsFocus: null });
  });

  it("si localStorage falla al guardar, la preferencia se aplica igual y no lanza", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("quota", "QuotaExceededError"); });
    expect(() => useUiStore.getState().setPref("themeMode", "light")).not.toThrow();
    expect(useUiStore.getState().prefs.themeMode).toBe("light");
    expect(() => useUiStore.getState().toggleSidebar()).not.toThrow();
  });

  it("arranca con valores por defecto si lo guardado esta corrupto o el almacenamiento lanza", async () => {
    localStorage.setItem("nexo.desktop.prefs.v1", "{no es json");
    vi.resetModules();
    const corrupt = await import("./uiStore");
    expect(corrupt.useUiStore.getState().prefs).toEqual(corrupt.DEFAULT_PREFS);
    localStorage.removeItem("nexo.desktop.prefs.v1");
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("denied", "SecurityError"); });
    vi.resetModules();
    const denied = await import("./uiStore");
    expect(denied.useUiStore.getState().prefs).toEqual(denied.DEFAULT_PREFS);
    expect(denied.useUiStore.getState().sidebarVisible).toBe(true);
  });

  it("el primer mensaje pendiente guarda las conversaciones que ya existian", () => {
    useUiStore.getState().setPendingPrompt("hola", ["a", "b"]);
    expect(useUiStore.getState().pendingPrompt).toMatchObject({ text: "hola", knownIds: ["a", "b"] });
    useUiStore.getState().setPendingPrompt(null);
    expect(useUiStore.getState().pendingPrompt).toBeNull();
  });
});
