import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ApprovalItem, BridgeEvent } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { RuntimeApprovals } from "./RuntimeApprovals";
const listeners = new Set<(event: BridgeEvent) => void>();
const requests = vi.fn((_cid: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const item: ApprovalItem = { id: "jobs:abc", source: "jobs", kind: "action", summary: "Revisar job persistido", risk: "high", created_at: "2026-10-25T00:00:00Z", project_id: "project-a", session_id: "a", job_id: "job_123456789abc" };
function emit(index: number, data: object, cid = "a") { const [, kind, id] = requests.mock.calls[index]; act(() => listeners.forEach((receive) => receive({ type: `${kind}.result`, id, conversation_id: cid, ...data } as BridgeEvent))); }
beforeEach(() => { setLanguage("es"); listeners.clear(); requests.mockClear(); (globalThis as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { requestView: requests as never, onEvent: (receive) => { listeners.add(receive); return () => { listeners.delete(receive); }; }, onSidecarState: () => () => {} }; });
afterEach(() => { cleanup(); vi.useRealTimers(); delete (globalThis as unknown as { nexo?: unknown }).nexo; });
it("consulta la cola, muestra riesgo y relee la solicitud antes de abrir su detalle", async () => {
  const opened = vi.fn(); const view = render(<RuntimeApprovals conversationId="a" controls onOpened={opened} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  emit(0, { items: [item] }, "other"); expect(screen.queryByText(item.summary)).toBeNull();
  emit(0, { items: [item] }); expect(await screen.findByText(/Riesgo: alto/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Revisar solicitud" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2)); expect(requests.mock.calls[1][1]).toBe("approval.get");
  emit(1, { item }); await waitFor(() => expect(requests).toHaveBeenCalledTimes(3));
  expect(requests.mock.calls[2][3]).toEqual({ operation: "open", approval_id: item.id });
  emit(2, { result: { status: "opened", target_conversation_id: "b", approval_id: null, confirmation_token: null, expires_at: null, details: {} } });
  await waitFor(() => expect(opened).toHaveBeenCalledWith("b")); view.unmount(); expect(listeners.size).toBe(0);
});
it("MCP: revisar no aprueba; exige token escrito y el grant del snapshot", async () => {
  render(<RuntimeApprovals conversationId="a" controls onOpened={vi.fn()} />); await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  const mcp = { ...item, id: "mcp:abc", source: "mcp", job_id: "" }; emit(0, { items: [mcp] });
  fireEvent.click(await screen.findByRole("button", { name: "Revisar solicitud" })); await waitFor(() => expect(requests).toHaveBeenCalledTimes(2)); emit(1, { item: mcp });
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(3)); emit(2, { result: { status: "approval_required", target_conversation_id: null, approval_id: "grant1", confirmation_token: "mcp write_file", expires_at: "2099-01-01T00:00:00Z", details: { tool: "write_file", payload_digest: "a".repeat(64), risk_class: "workspace_write" } } });
  fireEvent.click(await screen.findByRole("button", { name: "Aprobar" }));
  const dialog = await screen.findByRole("alertdialog"); const confirm = within(dialog).getByRole("button", { name: "Aprobar" }); expect(confirm.hasAttribute("disabled")).toBe(true);
  fireEvent.change(within(dialog).getByRole("textbox", { name: /mcp write_file/ }), { target: { value: "mcp write_file" } }); fireEvent.click(confirm);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(4));
  expect(requests.mock.calls[3][3]).toEqual({ operation: "approve", approval_id: mcp.id, grant_id: "grant1", confirmation_token: "mcp write_file" });
  emit(3, { result: { status: "approved", target_conversation_id: null, approval_id: null, confirmation_token: null, expires_at: null, details: {} } });
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(5)); emit(4, { items: [] }); expect(await screen.findByText("Solicitud MCP aprobada para un uso")).toBeTruthy();
});
it("MCP: conserva la escucha de una llamada autorizada mas alla de 30 segundos", async () => {
  render(<RuntimeApprovals conversationId="a" controls onOpened={vi.fn()} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  const mcp = { ...item, id: "mcp-client:abc", source: "mcp", job_id: "" };
  emit(0, { items: [mcp] });
  fireEvent.click(await screen.findByRole("button", { name: "Revisar solicitud" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  emit(1, { item: mcp });
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(3));
  emit(2, { result: { status: "approval_required", target_conversation_id: "a", approval_id: "long-grant",
    confirmation_token: "mcp external", expires_at: "2099-01-01T00:00:00Z",
    details: { tool: "external", payload_digest: "b".repeat(64), risk_class: "unknown" } } });
  fireEvent.click(await screen.findByRole("button", { name: "Aprobar" }));
  const dialog = await screen.findByRole("alertdialog", { name: "Confirmar decisión MCP" });
  fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "mcp external" } });
  vi.useFakeTimers();
  await act(async () => { fireEvent.click(within(dialog).getByRole("button", { name: "Aprobar" })); });
  expect(requests).toHaveBeenCalledTimes(4);
  await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
  expect(screen.queryByRole("alert")).toBeNull();
  await act(async () => { emit(3, { result: { status: "approved", target_conversation_id: "a", approval_id: null,
    confirmation_token: null, expires_at: null, details: { output: "resultado tardio real del contrato" } } }); });
  expect(requests).toHaveBeenCalledTimes(5);
  await act(async () => { emit(4, { items: [] }); });
  expect(screen.getByText("Solicitud MCP aprobada para un uso")).toBeTruthy();
  expect(screen.getByText("resultado tardio real del contrato")).toBeTruthy();
});
