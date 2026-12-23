import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { mergeInserted, useComposerBus } from "../components/composerBus";
import { useMissionStore } from "../mission/missionModel";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { ConversationScreen } from "./ConversationScreen";

function seed(commands: Array<{ name: string; available: boolean }> = []): void {
  const apply = useNexoStore.getState().applyEvent;
  apply({
    type: "conversation.catalog", active_conversation_id: "a",
    conversations: [{
      conversation_id: "a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask",
      reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
      created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
    }],
  });
  apply({ type: "conversation.history", conversation_id: "a", messages: [] });
  apply({
    type: "commands.catalog", conversation_id: "a",
    commands: commands.map((c) => ({ name: c.name, description: "", usage: c.name, arguments: [], keywords: [], available: c.available })),
  });
  useUiStore.setState({
    route: "conversation", history: ["conversation"], historyIndex: 0, panelOpen: true, panelTab: "plan",
    prefs: { ...DEFAULT_PREFS },
  });
}

const mission = {
  conversationId: "a", goal: "Subir la cobertura", status: "running" as const, phase: "build" as const,
  startedAt: new Date().toISOString(), stepsDone: 1, stepLimit: 10, autoApproveSafe: false,
  steps: [{ title: "Medir", state: "done" as const }],
  tree: [{ title: "Arbol de la mision", state: "running" as const, depth: 0 }],
  approvals: { autoApproved: 0, pending: 0 }, cloudSends: 0, worktree: null,
};

beforeEach(() => {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, commands: [] });
  useMissionStore.setState({ byConversation: {} });
  useComposerBus.setState({ request: null, drafts: {} });
  // jsdom mide 1024 px (panel superpuesto y cerrado al arrancar): se fija un ancho de escritorio.
  useUiStore.setState({ viewport: 1440, sidebarOverlayOpen: false, panelOverlayOpen: false });
});
afterEach(cleanup);

const input = () => screen.getByRole("textbox", { name: "Mensaje para Nexo" }) as HTMLTextAreaElement;

describe("pestana Plan del panel derecho", () => {
  it("sin mision muestra solo las tarjetas honestas, sin arbol", () => {
    seed();
    render(<ConversationScreen />);
    const pane = screen.getByRole("complementary", { name: "Plan" });
    expect(within(pane).getByRole("region", { name: "Subagentes de la misión" })).toBeTruthy();
    expect(within(pane).getByRole("region", { name: "Informe de la misión" })).toBeTruthy();
    expect(within(pane).getByRole("region", { name: "Crear una Pull Request" })).toBeTruthy();
    expect(within(pane).queryByText("Arbol de la mision")).toBeNull();
    expect(within(pane).getAllByText("No disponible todavía").length).toBeGreaterThan(0);
    // Sin IPC real: no hay botones de revelar ni de detener.
    expect(within(pane).queryByRole("button", { name: "Mostrar carpeta" })).toBeNull();
    expect(within(pane).queryByRole("button", { name: /Detener/ })).toBeNull();
  });

  it("con mision muestra el arbol y debajo las tarjetas", () => {
    seed();
    useMissionStore.getState().upsert(mission);
    render(<ConversationScreen />);
    const pane = screen.getByRole("complementary", { name: "Árbol de ejecución" });
    const tree = within(pane).getByText("Arbol de la mision");
    const cards = within(pane).getByRole("region", { name: "Subagentes de la misión" });
    expect(tree.compareDocumentPosition(cards) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("otras pestanas no montan las tarjetas", () => {
    seed();
    useUiStore.setState({ panelTab: "terminal" });
    render(<ConversationScreen />);
    expect(screen.queryByRole("region", { name: "Subagentes de la misión" })).toBeNull();
  });

  it("Abrir Diagnostico navega a la ruta diagnostics", () => {
    seed();
    render(<ConversationScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Abrir Diagnóstico" }));
    expect(useUiStore.getState().route).toBe("diagnostics");
  });
});

describe("MissionSummary en pantalla", () => {
  it("con mision activa y sin mensajes muestra el vacio de mision, no la bienvenida", () => {
    seed();
    useMissionStore.getState().upsert(mission);
    render(<ConversationScreen />);
    const log = screen.getByRole("log");
    expect(within(log).getByText("Todavía no hay mensajes de esta misión")).toBeTruthy();
    expect(screen.queryByText("Escribe tu mensaje en el compositor.")).toBeNull();
    expect(screen.queryByText("Nexo Desktop")).toBeNull();
  });

  it("sin mision conserva la bienvenida de conversacion", () => {
    seed();
    render(<ConversationScreen />);
    expect(screen.getByText("Escribe tu mensaje en el compositor.")).toBeTruthy();
    expect(screen.queryByText("Todavía no hay mensajes de esta misión")).toBeNull();
  });

  it("el resumen queda fuera del log de mensajes, como hermano previo de la transcripcion", () => {
    seed();
    useMissionStore.getState().upsert(mission);
    render(<ConversationScreen />);
    const container = screen.getByText("Subir la cobertura").closest(".conv-mission") as HTMLElement;
    expect(container).toBeTruthy();
    expect(container.closest("[role='log']")).toBeNull();
    expect(container.parentElement?.classList.contains("conv-scroll")).toBe(true);
    expect(container.nextElementSibling?.classList.contains("chat-v1")).toBe(true);
  });

  it("mission.css limita el resumen y le da su propio desplazamiento (min-height:0, sin tapar la transcripcion)", () => {
    const css = readFileSync(resolve(process.cwd(), "src/renderer/mission/mission.css"), "utf8").replace(/\/\*[\s\S]*?\*\//gu, "");
    const rule = (selector: string) => new RegExp(`${selector.replace(/\./gu, "\\.")}\\s*\\{([^}]*)\\}`, "u").exec(css)?.[1] ?? "";
    const wrap = rule(".conv-scroll > .conv-mission");
    expect(wrap).toMatch(/min-height:\s*0/u);
    expect(wrap).toMatch(/max-height:\s*\d+%/u);
    expect(wrap).toMatch(/flex:\s*0 1 auto/u);
    const card = rule(".conv-mission > .ms-card");
    expect(card).toMatch(/min-height:\s*0/u);
    expect(card).toMatch(/overflow-y:\s*auto/u);
    // La tarjeta generica no se encoge fuera de la conversacion.
    expect(rule(".ms-card")).not.toMatch(/min-height/u);
  });
});

describe("insertar comando en el compositor", () => {
  it("escribe el comando sin enviarlo y deja el foco y el cursor al final", async () => {
    seed([{ name: "/proc", available: true }]);
    const sendChat = vi.fn();
    useNexoStore.setState({ sendChat });
    render(<ConversationScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Insertar /proc list en el mensaje" }));
    await waitFor(() => expect(input().value).toBe("/proc list"));
    expect(sendChat).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(input());
    expect(input().selectionStart).toBe("/proc list".length);
    expect(useComposerBus.getState().request).toBeNull();
  });

  it("si ya hay texto lo anade detras con un espacio y no lo pisa; escribir despues no roba el foco", async () => {
    seed([{ name: "/mission", available: true }]);
    render(<ConversationScreen />);
    fireEvent.change(input(), { target: { value: "hola" } });
    fireEvent.click(screen.getByRole("button", { name: "Insertar /mission report en el mensaje" }));
    await waitFor(() => expect(input().value).toBe("hola /mission report "));
    // Mover el foco a otro sitio y teclear no vuelve a mover el cursor.
    input().blur();
    fireEvent.change(input(), { target: { value: "hola /mission report x" } });
    expect(document.activeElement).not.toBe(input());
  });

  it("una peticion hecha antes de montar el compositor se aplica al montarse", async () => {
    seed();
    act(() => useComposerBus.getState().insert("/ui status"));
    render(<ConversationScreen />);
    await waitFor(() => expect(input().value).toBe("/ui status"));
  });

  it("en StrictMode una peticion pendiente al montar se inserta una sola vez", async () => {
    seed();
    act(() => useComposerBus.getState().insert("/ui status"));
    render(<StrictMode><ConversationScreen /></StrictMode>);
    await waitFor(() => expect(useComposerBus.getState().request).toBeNull());
    expect(input().value).toBe("/ui status");
  });

  it("sin el comando en el catalogo no hay boton de insertar", () => {
    seed([{ name: "/proc", available: false }]);
    render(<ConversationScreen />);
    expect(screen.queryByRole("button", { name: /Insertar \/proc/ })).toBeNull();
  });
});

describe("composerBus", () => {
  it("mergeInserted reemplaza el vacio y anade tras un espacio", () => {
    expect(mergeInserted("", "/proc list")).toBe("/proc list");
    expect(mergeInserted("   ", "/proc list")).toBe("/proc list");
    expect(mergeInserted("hola  ", "/proc list")).toBe("hola /proc list");
  });

  it("consume ignora peticiones ya sustituidas y insert ignora el texto vacio", () => {
    const bus = useComposerBus.getState();
    bus.insert("a");
    const first = useComposerBus.getState().request!;
    bus.insert("b");
    useComposerBus.getState().consume(first.id);
    expect(useComposerBus.getState().request?.text).toBe("b");
    bus.insert("");
    expect(useComposerBus.getState().request?.text).toBe("b");
  });
});
