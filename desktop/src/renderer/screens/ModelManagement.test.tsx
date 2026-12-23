import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, ModelActionResult } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { ModelManagement } from "./ModelManagement";

const listeners = new Set<(event: BridgeEvent) => void>();
const requests = vi.fn((_cid: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const value = (extra: Partial<ModelActionResult> = {}): ModelActionResult => ({ operation: "status", status: "ok", summary: "Configuracion", details: { profiles: [{ alias: "local_default", provider: "ollama", model: "tiny", scope: "local", enabled: true }], fallback_order: ["local_default"] }, approval_id: null, confirmation_token: null, expires_at: null, ...extra });
function emit(index: number, result: ModelActionResult, cid?: string) {
  const [owner, , id] = requests.mock.calls[index];
  act(() => listeners.forEach((receive) => receive({ type: "model.action.result", id, conversation_id: cid ?? owner, result })));
}
async function start() {
  const view = render(<ModelManagement conversationId="a" />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1)); emit(0, value());
  await waitFor(() => expect(screen.getByRole("button", { name: "Probar conexión" }).hasAttribute("disabled")).toBe(false));
  return view;
}
beforeEach(() => {
  setLanguage("es"); listeners.clear(); requests.mockClear();
  (globalThis as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { requestView: requests as never, onEvent: (receive) => { listeners.add(receive); return () => { listeners.delete(receive); }; }, onSidecarState: () => () => {} };
});
afterEach(() => { cleanup(); delete (globalThis as unknown as { nexo?: unknown }).nexo; });

it("prueba conexion y presenta la latencia de la respuesta correlada", async () => {
  await start(); fireEvent.click(screen.getByRole("button", { name: "Probar conexión" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  expect(requests.mock.calls[1][3]).toEqual({ operation: "connection", alias: "local_default" });
  emit(1, value({ operation: "connection", summary: "Conexion disponible", details: { latency_ms: 9 } }), "other");
  expect(screen.queryByRole("status")).toBeNull();
  emit(1, value({ operation: "connection", summary: "Conexion disponible", details: { latency_ms: 9 } }));
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("9 ms"));
});

it("la descarga requiere grant y token escrito; cerrar el dialogo no descarga", async () => {
  await start(); fireEvent.click(screen.getByRole("button", { name: "Descargar modelo local" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  emit(1, value({ operation: "download", status: "approval_required", summary: "Confirma descarga", details: {}, approval_id: "grant-one", confirmation_token: "models", expires_at: "2099-01-01T00:00:00Z" }));
  const confirm = await screen.findByRole("button", { name: "Confirmar" });
  expect(confirm.hasAttribute("disabled")).toBe(true);
  fireEvent.change(screen.getByRole("textbox", { name: /models/ }), { target: { value: "models" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(3));
  expect(requests.mock.calls[2][3]).toEqual({ operation: "download", alias: "local_default", model: "tiny", approval_id: "grant-one", confirmation_token: "models" });
  emit(2, value({ operation: "download", summary: "Modelo descargado", details: {} }));
  await screen.findByRole("status");
});

it("muestra resultados del benchmark local y limpia suscripciones al salir", async () => {
  const view = await start(); fireEvent.click(screen.getByRole("button", { name: "Ejecutar benchmark local" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  emit(1, value({ operation: "benchmark", summary: "Benchmark local", details: { aliases: { local_default: { status: "OK", latency_ms: 7, tokens_per_second: 20 } } } }));
  expect(await screen.findByRole("table")).toBeTruthy();
  expect(screen.getByRole("cell", { name: "20" })).toBeTruthy();
  view.unmount(); expect(listeners.size).toBe(0);
});
