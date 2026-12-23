// Armazon v1: actividad de Inicio, fechas de la barra lateral, borrado con
// confirmacion (palabra opcional) y radios de Ajustes con teclado.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { heatmap } from "../screens/HomeScreen";
import { SettingsScreen } from "../screens/SettingsScreen";
import { dateGroup } from "./selectors";
import { Sidebar } from "./Sidebar";
import { nextRadioIndex } from "../ui/radioKeys";

const iso = (date: Date) => date.toISOString();
const summary = (conversation_id: string, updated_at: string, extra: Partial<ConversationSummary> = {}): ConversationSummary => ({
  conversation_id, title: `Conversacion ${conversation_id}`, project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: updated_at, updated_at, archived_at: null, ...extra,
});

describe("Inicio y fechas en hora local", () => {
  it("el heatmap cuenta por dia local y coloca hoy en la ultima columna de la fila correcta", () => {
    const now = new Date(2026, 9, 7, 9, 30);
    const today = new Date(2026, 9, 7, 0, 5);
    const yesterday = new Date(2026, 9, 6, 23, 55);
    const cells = heatmap([summary("a", iso(today)), summary("b", iso(today)), summary("c", iso(yesterday)), summary("old", iso(new Date(2025, 0, 1)))], now);
    expect(cells).toHaveLength(7 * 26);
    expect(cells[6 * 26 + 25]).toBe(4); // hoy: 2 conversaciones (maximo)
    expect(cells[5 * 26 + 25]).toBe(2); // ayer: 1 de 2
    expect(cells.filter((level) => level > 0)).toHaveLength(2); // lo de hace un ano no entra
  });

  it("agrupa por dia natural local, no por 24 h", () => {
    const now = new Date(2026, 9, 7, 0, 10);
    expect(dateGroup(iso(new Date(2026, 9, 7, 0, 1)), now)).toBe("today");
    expect(dateGroup(iso(new Date(2026, 9, 6, 23, 59)), now)).toBe("yesterday");
    expect(dateGroup(iso(new Date(2026, 9, 1, 12)), now)).toBe("week");
    expect(dateGroup(iso(new Date(2026, 8, 20)), now)).toBe("older");
    expect(dateGroup("no es fecha", now)).toBe("older");
  });
});

describe("barra lateral: borrar con confirmacion", () => {
  const deleteConversation = vi.fn();
  const now = iso(new Date());
  beforeEach(() => {
    deleteConversation.mockReset();
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { deleteConversation, activateConversation: vi.fn(), requestConversation: vi.fn(), requestStatus: vi.fn(), listModels: vi.fn(), listCommands: vi.fn(), listCredentials: vi.fn() };
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, conversationSearch: "" });
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary("a", now), summary("b", now, { runtime_status: "running" }), summary("z", now, { archived_at: now })], active_conversation_id: "a" });
    useUiStore.setState({ route: "home", sidebarFilter: "all", projectFilter: null, searchOpen: false, prefs: { ...DEFAULT_PREFS } });
  });
  afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

  const openDeleteDialog = async (title: string) => {
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`Acciones de Conversacion ${title}`, "u") }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Borrar/u }));
    return screen.findByRole("alertdialog");
  };
  const isDisabled = (button: HTMLElement) => button.hasAttribute("disabled") || button.getAttribute("data-disabled") === "true";

  it("separa las archivadas y ofrece borrar tambien la abierta y la que trabaja, diciendo que pasara", async () => {
    render(<Sidebar />);
    expect(screen.getByRole("region", { name: "Archivadas" })).toBeTruthy();
    for (const [title, description] of [
      ["a", "Elimina la abierta y pasa a otra"],
      ["b", "Detiene su trabajo y la elimina"],
      ["z", "Elimina la conversación y su historial"],
    ] as const) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(`Acciones de Conversacion ${title}`, "u") }));
      const del = await screen.findByRole("menuitem", { name: /Borrar/u });
      expect(del.getAttribute("aria-disabled")).toBeNull();
      expect(within(del).getByText(description)).toBeTruthy();
      fireEvent.keyDown(del, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("menuitem", { name: /Borrar/u })).toBeNull());
    }
  });

  it("el dialogo avisa de que es la abierta y de que tiene trabajo en curso; una libre no lleva avisos", async () => {
    render(<Sidebar />);
    const open = await openDeleteDialog("a");
    expect(within(open).getByText("Es la conversación abierta")).toBeTruthy();
    expect(within(open).queryByText("Tiene trabajo en curso")).toBeNull();
    fireEvent.click(within(open).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());

    const busy = await openDeleteDialog("b");
    expect(within(busy).getByText("Tiene trabajo en curso")).toBeTruthy();
    expect(within(busy).getByText(/Se detendrá antes de borrarla/u)).toBeTruthy();
    fireEvent.click(within(busy).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());

    useNexoStore.setState({ activeConversationId: null });
    const free = await openDeleteDialog("z");
    expect(within(free).queryByText("Es la conversación abierta")).toBeNull();
    expect(within(free).queryByText("Tiene trabajo en curso")).toBeNull();
  });

  it("con la palabra activada solo borra al escribirla (sin importar mayusculas ni espacios) y envia la confirmacion exacta del motor", async () => {
    useNexoStore.setState({ activeConversationId: null });
    render(<Sidebar />);
    const dialog = await openDeleteDialog("z");
    const input = within(dialog).getByRole("textbox", { name: /Para confirmar, escribe/u });
    const confirm = within(dialog).getByRole("button", { name: /Borrar definitivamente/u });
    expect(isDisabled(confirm)).toBe(true);
    fireEvent.change(input, { target: { value: "borr" } });
    expect(isDisabled(confirm)).toBe(true);
    fireEvent.change(input, { target: { value: "  Borrar " } });
    expect(isDisabled(confirm)).toBe(false);
    await act(async () => { fireEvent.click(confirm); });
    await waitFor(() => expect(deleteConversation).toHaveBeenCalledTimes(1));
    // La persona teclea una palabra; al motor llega la frase exacta `borrar <id>` y el updated_at vigente.
    expect(deleteConversation.mock.calls[0]).toEqual(["z", "borrar z", now]);
  });

  it("con la palabra apagada no hay campo: el boton del dialogo basta, tambien para la abierta con trabajo", async () => {
    useUiStore.setState({ prefs: { ...DEFAULT_PREFS, confirmDeletePhrase: false } });
    useNexoStore.setState({ activeConversationId: "b" });
    render(<Sidebar />);
    const dialog = await openDeleteDialog("b");
    expect(within(dialog).queryByRole("textbox")).toBeNull();
    // Abierta y trabajando a la vez: un solo aviso, no dos.
    expect(within(dialog).getAllByRole("note")).toHaveLength(1);
    expect(within(dialog).getByText("Es la abierta y tiene trabajo en curso")).toBeTruthy();
    // Sin campo, el foco inicial cae en lo seguro (Cancelar), no en el boton destructivo.
    await waitFor(() => expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Cancelar" })));
    const confirm = within(dialog).getByRole("button", { name: /Borrar definitivamente/u });
    expect(isDisabled(confirm)).toBe(false);
    await act(async () => { fireEvent.click(confirm); });
    await waitFor(() => expect(deleteConversation).toHaveBeenCalledTimes(1));
    expect(deleteConversation.mock.calls[0]).toEqual(["b", "borrar b", now]);
  });

  it("cancelar no borra y deja el campo limpio para la proxima vez", async () => {
    useNexoStore.setState({ activeConversationId: null });
    render(<Sidebar />);
    const first = await openDeleteDialog("z");
    fireEvent.change(within(first).getByRole("textbox"), { target: { value: "borrar" } });
    fireEvent.click(within(first).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(deleteConversation).not.toHaveBeenCalled();
    const second = await openDeleteDialog("z");
    expect((within(second).getByRole("textbox") as HTMLInputElement).value).toBe("");
  });
});

describe("Ajustes > Apariencia con teclado", () => {
  beforeEach(() => useUiStore.setState({ prefs: { ...DEFAULT_PREFS } }));
  afterEach(cleanup);

  it("nextRadioIndex es circular y soporta Inicio/Fin", () => {
    expect(nextRadioIndex("ArrowRight", 2, 3)).toBe(0);
    expect(nextRadioIndex("ArrowUp", 0, 3)).toBe(2);
    expect(nextRadioIndex("End", 0, 3)).toBe(2);
    expect(nextRadioIndex("Home", 2, 3)).toBe(0);
    expect(nextRadioIndex("a", 0, 3)).toBeNull();
  });

  it("cada grupo es una sola parada de Tab y las flechas cambian la preferencia", () => {
    render(<SettingsScreen />);
    const theme = screen.getByRole("radiogroup", { name: "Tema" });
    const radios = within(theme).getAllByRole("radio");
    expect(radios.filter((radio) => radio.tabIndex === 0)).toHaveLength(1);
    fireEvent.keyDown(radios[0], { key: "ArrowRight" });
    expect(useUiStore.getState().prefs.themeMode).toBe("light");
    const accent = screen.getByRole("radiogroup", { name: "Acento" });
    const swatches = within(accent).getAllByRole("radio");
    expect(swatches.filter((radio) => radio.tabIndex === 0)).toHaveLength(1);
    fireEvent.keyDown(swatches[0], { key: "End" });
    expect(useUiStore.getState().prefs.accent).toBe("coral");
    expect(document.activeElement).toBe(within(accent).getAllByRole("radio")[3]);
  });
});
