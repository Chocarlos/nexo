import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, IsolationView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { IsolationSection } from "./IsolationSection";

const listeners = new Set<(event: BridgeEvent) => void>();
const request = vi.fn((_conversation: string, _kind: string, _args: Record<string, unknown>, id: string) => id);
const base: IsolationView = {
  preferences: { mode: "untrusted_only", provider: "auto", image: "python:3.12-slim", memory: "2g", cpus: "2", pids_limit: 256, session: "oneshot", host_on_approval: false },
  status: { kind: "none", provider: "none", available: false, real: false, can_execute: false, wrapper_ready: false, reason: "no se detecto un tier de aislamiento real", risk_profile: null },
  restart_required: false,
  env_locked: [],
};
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "t", updated_at: "t", archived_at: null });
function emit(event: BridgeEvent) { act(() => { useNexoStore.getState().applyEvent(event); for (const receive of listeners) receive(event); }); }
function reply(index: number, isolation: IsolationView, foreignId?: string) { const [conversation, , , id] = request.mock.calls[index]; emit({ type: "isolation.changed", id: foreignId ?? id, conversation_id: conversation, isolation }); }
async function load(view = base) { await waitFor(() => expect(request).toHaveBeenCalledTimes(1)); reply(0, view); await screen.findByRole("radiogroup", { name: "Cuándo aislar" }); }

const confirmation = { approval_id: "hgrant_" + "a".repeat(32), confirmation_token: "confirmar aislamiento" };
async function confirm(index: number) {
  reply(index, { ...base, confirmation });
  const dialog = await screen.findByRole("alertdialog");
  const entry = dialog.querySelector("input")!;
  expect(entry.value).toBe("");
  fireEvent.change(entry, { target: { value: confirmation.confirmation_token } });
  fireEvent.keyDown(entry, { key: "Enter" });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(index + 2));
}

beforeEach(() => {
  setLanguage("es"); listeners.clear(); request.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, turnInFlight: false, sendPending: false, messages: [], capabilities: { features: { isolation_settings: 1 } } } as never);
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a")] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { requestIsolation: request as never, onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {} };
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

it("lee las preferencias al abrir y muestra el tier real que usa el runtime", async () => {
  render(<IsolationSection />); await load();
  expect(request.mock.calls[0].slice(0, 3)).toEqual(["a", "isolation.get", {}]);
  expect(screen.getByText("Sin aislamiento real")).toBeTruthy();
  expect(screen.getByText("no se detecto un tier de aislamiento real")).toBeTruthy();
  expect(screen.getByText(/Los repositorios de confianza corren en tu máquina/)).toBeTruthy();
});

it("cambia el modo solo cuando el runtime confirma", async () => {
  render(<IsolationSection />); await load();
  fireEvent.click(screen.getByRole("radio", { name: "Estricto" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1].slice(0, 3)).toEqual(["a", "isolation.set", { mode: "strict", prepare: true }]);
  expect(screen.getByRole("radio", { name: "Solo repos no confiables" }).getAttribute("aria-checked")).toBe("true");
  reply(1, { ...base, preferences: { ...base.preferences, mode: "strict" } }, "foreign");
  expect(screen.getByText(/Los repositorios de confianza corren en tu máquina/)).toBeTruthy();
  await confirm(1);
  expect(request.mock.calls[2][2]).toEqual({ mode: "strict", ...confirmation });
  reply(2, { ...base, preferences: { ...base.preferences, mode: "strict" } });
  await waitFor(() => expect(screen.getByText(/Todo repositorio se trata como no confiable/)).toBeTruthy());
});

it("envia solo los ajustes avanzados que cambiaron y avisa si hace falta reiniciar", async () => {
  render(<IsolationSection />); await load();
  const apply = screen.getByRole("button", { name: "Aplicar" }) as HTMLButtonElement;
  expect(apply.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Memoria máxima"), { target: { value: "4g" } });
  fireEvent.change(screen.getByLabelText("Procesos máximos"), { target: { value: "512" } });
  expect(apply.disabled).toBe(false);
  fireEvent.click(apply);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1].slice(0, 3)).toEqual(["a", "isolation.set", { memory: "4g", pids_limit: 512, prepare: true }]);
  await confirm(1);
  reply(2, { ...base, preferences: { ...base.preferences, memory: "4g", pids_limit: 512 }, restart_required: true, env_locked: ["NEXO_SANDBOX_MEMORY"] });
  await screen.findByText("Reinicia Nexo para aplicar el proveedor, la imagen y los límites.");
  expect(screen.getByText(/NEXO_SANDBOX_MEMORY/)).toBeTruthy();
  expect((screen.getByLabelText("Memoria máxima") as HTMLInputElement).value).toBe("4g");
});

it("conserva el ultimo estado y ofrece reintentar cuando el runtime esta ocupado o rechaza", async () => {
  render(<IsolationSection />); await load();
  fireEvent.click(screen.getByRole("radio", { name: "Siempre que se pueda" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  emit({ type: "error", id: request.mock.calls[1][3], conversation_id: "a", message: "isolation.set: ValueError: mode debe ser uno de" } as never);
  await screen.findByRole("alert");
  expect(screen.getByRole("alert").textContent).toContain("rechazó");
  expect(screen.getByRole("radiogroup", { name: "Cuándo aislar" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Volver a consultar" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
});

it("explica que no esta disponible si el runtime no negocia la feature", async () => {
  useNexoStore.setState({ capabilities: { features: {} } } as never);
  render(<IsolationSection />);
  expect(await screen.findByText("Este runtime no permite gestionar el aislamiento desde Desktop.")).toBeTruthy();
  expect(request).not.toHaveBeenCalled();
});

it("exige una decision escrita para cambiar la ejecucion en el equipo", async () => {
  render(<IsolationSection />); await load();
  const hostSwitch = () => screen.getByRole("switch", { name: "Ejecutar en mi equipo lo que apruebo" });
  fireEvent.click(hostSwitch());
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  reply(1, { ...base, confirmation });
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("bajo tu responsabilidad");
  fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
  expect(request).toHaveBeenCalledTimes(2);
  fireEvent.click(hostSwitch());
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  await confirm(2);
  expect(request.mock.calls[3][2]).toEqual({ host_on_approval: true, ...confirmation });
  reply(3, { ...base, preferences: { ...base.preferences, host_on_approval: true } });
  await waitFor(() => expect((hostSwitch() as HTMLInputElement).checked).toBe(true));
  fireEvent.click(hostSwitch());
  await waitFor(() => expect(request).toHaveBeenCalledTimes(5));
  expect(request.mock.calls[4][2]).toEqual({ host_on_approval: false, prepare: true });
});

it("muestra el estado detecting y re-consulta hasta que el tier se conoce", async () => {
  render(<IsolationSection />);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  reply(0, { ...base, status: { ...base.status, kind: "unknown", provider: "unknown", reason: "detecting" } });
  await waitFor(() => expect(screen.getByText("Detectando aislamiento…")).toBeTruthy());
  expect(screen.getByText(/WSL2 en frío puede tardar/)).toBeTruthy();
  // Reintento automatico a los ~2.5 s (NEXO-bt4: el sondeo de WSL2 fria tarda hasta ~25 s).
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2), { timeout: 5000 });
  expect(request.mock.calls[1].slice(0, 3)).toEqual(["a", "isolation.get", {}]);
  reply(1, base);
  expect(await screen.findByText("Sin aislamiento real")).toBeTruthy();
  expect(screen.queryByText("Detectando aislamiento…")).toBeNull();
});
