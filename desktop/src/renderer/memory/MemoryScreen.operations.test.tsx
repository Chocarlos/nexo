import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi, SidecarState } from "../bridge";
import "../i18n";
import { useNexoStore } from "../store";
import { MemoryScreen } from "./MemoryScreen";
import { disposeInstructionsOperations, INSTRUCTIONS_APPROVAL_TIMEOUT_MS, INSTRUCTIONS_TIMEOUT_MS, useInstructionsStore } from "./instructionsState";

const summary: ConversationSummary = {
  conversation_id: "c1", title: "Proyecto", project_id: null, primary_working_directory: null,
  permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
const handlers = new Set<(event: BridgeEvent) => void>();
const sidecarHandlers = new Set<(state: SidecarState) => void>();
let runTool: ReturnType<typeof vi.fn<NexoBridgeApi["runTool"]>>;
let cancel: ReturnType<typeof vi.fn<NexoBridgeApi["cancel"]>>;
let sequence: number;
let request: { id: string; operationId: string; name: string };
function emit(event: BridgeEvent): void {
  act(() => {
    useNexoStore.getState().applyEvent(event);
    for (const handler of [...handlers]) handler(event);
  });
}
function acknowledge(): void {
  sequence += 1;
  request = { id: runTool.mock.lastCall![6]!, operationId: `tool:${sequence}`, name: runTool.mock.lastCall![1] as string };
  emit({ type: "ack", conversation_id: "c1", id: request.id, operation_id: request.operationId });
  emit({ type: "runtime.status", conversation_id: "c1", status: "running", operation_id: request.operationId });
}
function result(payload: Record<string, unknown>, finish = true): void {
  const current = request;
  emit({ type: "tool.result", conversation_id: "c1", id: current.id, name: current.name, result: payload,
    ...(payload.requires_approval === true ? { turn_id: current.operationId } : {}) });
  if (finish) emit({ type: "runtime.status", conversation_id: "c1", operation_id: current.operationId,
    status: payload.requires_approval === true ? "awaiting_approval" : "idle" });
}
function startSearch(): void {
  render(<MemoryScreen />);
  fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
  fireEvent.click(screen.getByRole("button", { name: "Buscar NEXO.md" }));
}
function startRead(): void {
  startSearch(); acknowledge();
  result({ status: "ok", artifacts: { results: [{ path: "NEXO.md" }] } });
  expect(runTool.mock.lastCall![1]).toBe("read_file");
}
function loadDocument(): void {
  startRead(); acknowledge();
  result({ status: "ok", output: "original", artifacts: { path: "NEXO.md", extractor: "text" } });
}
function startSave(): void {
  loadDocument();
  fireEvent.click(screen.getByRole("button", { name: "Editar" }));
  fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "propuesto" } });
  fireEvent.click(screen.getByRole("button", { name: "Guardar cambios…" }));
  fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
  expect(runTool.mock.lastCall![1]).toBe("write_file");
}

beforeEach(() => {
  disposeInstructionsOperations(); useInstructionsStore.setState({ documents: {} });
  handlers.clear(); sidecarHandlers.clear(); sequence = 0;
  runTool = vi.fn(); cancel = vi.fn();
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    runTool, cancel,
    onEvent: (handler) => { handlers.add(handler); return () => { handlers.delete(handler); }; },
    onSidecarState: (handler) => { sidecarHandlers.add(handler); return () => { sidecarHandlers.delete(handler); }; },
  };
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, activeFile: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, toasts: [] });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary], active_conversation_id: "c1" });
});
afterEach(() => {
  cleanup(); disposeInstructionsOperations(); useInstructionsStore.setState({ documents: {} });
  vi.useRealTimers(); delete (window as unknown as { nexo?: unknown }).nexo;
});

describe("salidas adversariales de NEXO.md (A14)", () => {
  it("no captura ack ni estado de otra peticion mientras espera la propia", () => {
    startSearch();
    emit({ type: "ack", conversation_id: "c1", id: "desktop-tool-foreign", operation_id: "tool:foreign" });
    emit({ type: "runtime.status", conversation_id: "c1", status: "failed", operation_id: "tool:foreign" });
    expect(useInstructionsStore.getState().documents.c1.phase).toBe("searching");
    acknowledge();
    result({ status: "ok", artifacts: { results: [{ path: "NEXO.md" }] } });
    expect(runTool.mock.lastCall![1]).toBe("read_file");
  });
  const stages = [{ name: "búsqueda", start: startSearch }, { name: "lectura", start: startRead }, { name: "guardado", start: startSave }];
  for (const stage of stages) {
    describe(stage.name, () => {
      it("consume busy sin ack y ofrece Reintentar", () => {
        stage.start();
        emit({ type: "busy", conversation_id: "c1", id: runTool.mock.lastCall![6] });
        expect(screen.getByRole("alert").textContent).toContain("ocupada");
        expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
        expect(screen.queryByRole("button", { name: "Buscando…" })).toBeNull();
      });
      it("consume error sin tool.result y conserva el borrador", () => {
        stage.start();
        emit({ type: "error", conversation_id: "c1", message: "fallo real del runtime" });
        expect(screen.getByRole("alert").textContent).toContain("fallo real del runtime");
        expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
        if (stage.name === "guardado") expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("propuesto");
      });
      for (const status of ["failed", "interrupted"] as const) {
        it(`consume runtime.status ${status} correlacionado`, () => {
          stage.start(); acknowledge();
          emit({ type: "runtime.status", conversation_id: "c1", status, operation_id: request.operationId });
          expect(screen.getByRole("alert")).toBeTruthy();
          expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
          expect(useInstructionsStore.getState().documents.c1.phase).toBe("failed");
        });
      }
      it("consume el resultado cancelled y limpia las suscripciones", () => {
        stage.start(); acknowledge();
        result({ status: "cancelled", blocked_reason: "cancelled" });
        expect(screen.getByRole("alert").textContent).toContain("se canceló");
        expect(handlers.size).toBe(0); expect(sidecarHandlers.size).toBe(0);
      });
      it("consume desconexión, libera el estado y permite reintento al reconectar", () => {
        stage.start();
        act(() => { useNexoStore.getState().setSidecarState("down"); for (const handler of [...sidecarHandlers]) handler("down"); });
        expect(screen.getByRole("alert").textContent).toContain("conexión");
        expect(useInstructionsStore.getState().documents.c1.phase).toBe("failed");
        act(() => useNexoStore.getState().setSidecarState("ready"));
        expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
      });
      it("vence el timeout aunque no llegue ningún evento", () => {
        vi.useFakeTimers(); stage.start();
        act(() => vi.advanceTimersByTime(INSTRUCTIONS_TIMEOUT_MS));
        expect(screen.getByRole("alert").textContent).toContain("a tiempo");
        expect(useInstructionsStore.getState().documents.c1.phase).toBe("failed");
        expect(handlers.size).toBe(0);
      });
      it("ignora resultados de otra petición y un idle ajeno", () => {
        stage.start(); acknowledge();
        emit({ type: "tool.result", conversation_id: "c1", id: "desktop-tool-ajena", name: request.name, result: { status: "ok", output: "intruso", artifacts: { path: "NEXO.md", results: [] } } });
        emit({ type: "runtime.status", conversation_id: "c1", status: "idle", operation_id: "tool:ajena" });
        expect(useInstructionsStore.getState().documents.c1.phase).not.toBe("saved");
        expect(useInstructionsStore.getState().documents.c1.phase).not.toBe("failed");
        expect(screen.queryByText("Guardado")).toBeNull();
      });
      it("idle propio sin resultado no se interpreta como éxito", () => {
        stage.start(); acknowledge();
        emit({ type: "runtime.status", conversation_id: "c1", status: "idle", operation_id: request.operationId });
        expect(screen.getByRole("alert").textContent).toContain("sin confirmar el resultado");
        expect(screen.queryByText("Guardado")).toBeNull();
      });
    });
  }

  it("espera el resultado de búsqueda y su idle antes de leer, ignorando idle ajeno", () => {
    startSearch(); acknowledge();
    const search = request;
    result({ status: "ok", artifacts: { results: [{ path: "NEXO.md" }] } }, false);
    expect(runTool).toHaveBeenCalledTimes(1);
    emit({ type: "runtime.status", conversation_id: "c1", status: "idle", operation_id: "tool:ajena" });
    expect(runTool).toHaveBeenCalledTimes(1);
    emit({ type: "runtime.status", conversation_id: "c1", status: "idle", operation_id: search.operationId });
    expect(runTool).toHaveBeenCalledTimes(2);
    expect(runTool.mock.lastCall![1]).toBe("read_file");
  });

  it("no lanza consultas si la conversación ya está ocupada", () => {
    emit({ type: "runtime.status", conversation_id: "c1", status: "running", operation_id: "t:ajeno" });
    render(<MemoryScreen />); fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    expect(screen.getByRole("button", { name: "Buscar NEXO.md" }).hasAttribute("disabled")).toBe(true);
    expect(runTool).not.toHaveBeenCalled();
  });

  it("rechaza una lectura con ruta distinta aunque tenga el request ID propio", () => {
    startRead(); acknowledge(); result({ status: "ok", output: "intruso", artifacts: { path: "otra.md", extractor: "text" } });
    expect(screen.getByRole("alert").textContent).toContain("leer NEXO.md");
    expect(screen.queryByText("intruso")).toBeNull();
  });

  it("un resultado tardío del intento previo no resuelve el reintento", () => {
    startSearch(); acknowledge(); const previous = request;
    emit({ type: "runtime.status", conversation_id: "c1", status: "failed", operation_id: previous.operationId });
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" })); acknowledge();
    emit({ type: "tool.result", conversation_id: "c1", id: previous.id, name: "search_files", result: { status: "ok", artifacts: { results: [] } } });
    expect(screen.getByRole("button", { name: "Buscando…" })).toBeTruthy();
    result({ status: "ok", artifacts: { results: [] } });
    expect(screen.getByRole("alert").textContent).toContain("No se encontró");
  });

  it("un error global correlacionado libera la operación", () => {
    startSearch(); acknowledge(); emit({ type: "error", id: request.id, message: "petición rechazada" });
    expect(screen.getByRole("alert").textContent).toContain("petición rechazada");
  });

  it("la operación pendiente sigue consumiendo su error al cambiar de conversación", () => {
    startSearch(); acknowledge(); const previous = request;
    emit({ type: "conversation.catalog", conversations: [summary, { ...summary, conversation_id: "c2" }], active_conversation_id: "c2" });
    emit({ type: "error", conversation_id: "c1", id: previous.id, message: "error anterior" });
    expect(screen.queryByText(/error anterior/)).toBeNull();
    expect(useInstructionsStore.getState().documents.c1.phase).toBe("failed");
    expect(useInstructionsStore.getState().documents.c2).toBeUndefined();
    expect(handlers.size).toBe(0);
  });
});

describe("aprobación real de write_file", () => {
  function requestApproval(strict = false): { id: string; operationId: string; name: string } {
    startSave(); acknowledge(); const pending = request;
    result({ status: "blocked", requires_approval: true, approval_id: "approval-1", confirm_strict: strict,
      ...(strict ? { confirmation_token: "write_file NEXO.md" } : {}), blocked_reason: "approval_required" });
    return pending;
  }
  it("reenvía exactamente el contenido con autorización server-owned y token humano", () => {
    const pending = requestApproval(true);
    expect(screen.queryByText("Guardado")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Revisar aprobación" }));
    const dialog = screen.getByRole("alertdialog", { name: "¿Autorizar la escritura de NEXO.md?" });
    const approve = within(dialog).getByRole("button", { name: "Autorizar escritura" });
    expect(approve.hasAttribute("disabled")).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "write_file NEXO.md" } });
    fireEvent.click(approve);
    expect(runTool).toHaveBeenLastCalledWith("c1", "write_file", { path: "NEXO.md", content: "propuesto" }, "approval-1", "write_file NEXO.md", pending.operationId, expect.stringMatching(/^desktop-tool-/));
    acknowledge(); result({ status: "ok" });
    expect(screen.getByText("Guardado")).toBeTruthy();
    expect(useInstructionsStore.getState().documents.c1.file?.originalContent).toBe("propuesto");
  });
  it("rechazar pide revocar la aprobación y no anuncia éxito por su ack", () => {
    const pending = requestApproval();
    fireEvent.click(screen.getByRole("button", { name: "Rechazar escritura" }));
    expect(cancel).toHaveBeenCalledWith("c1", pending.operationId);
    emit({ type: "ack", conversation_id: "c1", id: "desktop-cancel" });
    expect(useInstructionsStore.getState().documents.c1.phase).toBe("awaitingApproval");
    emit({ type: "runtime.status", conversation_id: "c1", status: "interrupted", operation_id: pending.operationId });
    expect(screen.getByRole("alert").textContent).toContain("se canceló");
    expect(runTool.mock.calls.filter((call) => call[1] === "write_file")).toHaveLength(1);
  });
  it("awaiting_approval vence y mantiene el borrador", () => {
    vi.useFakeTimers(); const pending = requestApproval();
    act(() => vi.advanceTimersByTime(INSTRUCTIONS_APPROVAL_TIMEOUT_MS));
    expect(screen.getByRole("alert").textContent).toContain("a tiempo");
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("propuesto");
    expect(screen.queryByText("Guardado")).toBeNull();
    expect(handlers.size).toBe(0);
    expect(cancel).toHaveBeenCalledWith("c1", pending.operationId);
    expect(screen.getByRole("button", { name: "Rechazar escritura" }).hasAttribute("disabled")).toBe(false);
    emit({ type: "runtime.status", conversation_id: "c1", status: "interrupted", operation_id: pending.operationId });
    expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
  });
  it("busy al reenviar la aprobación conserva una vía para revocar el gate original", () => {
    const pending = requestApproval();
    fireEvent.click(screen.getByRole("button", { name: "Revisar aprobación" }));
    fireEvent.click(screen.getByRole("button", { name: "Autorizar escritura" }));
    emit({ type: "busy", conversation_id: "c1", id: runTool.mock.lastCall![6] });
    expect(screen.getByRole("alert")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Rechazar escritura" }));
    expect(cancel).toHaveBeenCalledWith("c1", pending.operationId);
  });
  it("el timeout de la escritura autorizada cancela su nueva operación y conserva el gate original", () => {
    vi.useFakeTimers(); const pending = requestApproval();
    fireEvent.click(screen.getByRole("button", { name: "Revisar aprobación" }));
    fireEvent.click(screen.getByRole("button", { name: "Autorizar escritura" }));
    acknowledge(); const writing = request;
    act(() => vi.advanceTimersByTime(INSTRUCTIONS_TIMEOUT_MS));
    expect(cancel).toHaveBeenCalledWith("c1", writing.operationId);
    expect(cancel).toHaveBeenCalledWith("c1", pending.operationId);
    expect(screen.getByRole("alert").textContent).toContain("a tiempo");
    emit({ type: "runtime.status", conversation_id: "c1", status: "interrupted", operation_id: writing.operationId });
    expect(screen.getByRole("button", { name: "Reintentar" }).hasAttribute("disabled")).toBe(false);
    expect(screen.queryByText("Guardado")).toBeNull();
  });
  it("too_late no cancela una escritura ya comprometida", () => {
    startSave(); acknowledge();
    emit({ type: "activity", conversation_id: "c1", kind: "cancel", payload: { status: "too_late", operation_id: request.operationId } });
    expect(useInstructionsStore.getState().documents.c1.phase).toBe("saving");
    result({ status: "ok" }); expect(screen.getByText("Guardado")).toBeTruthy();
  });
  it("reintentar un guardado fallido exige otra confirmación antes/después", () => {
    startSave(); acknowledge(); result({ status: "failed", blocked_reason: "disk_full" });
    const writes = runTool.mock.calls.filter((call) => call[1] === "write_file").length;
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    const dialog = screen.getByRole("alertdialog", { name: "¿Guardar NEXO.md?" });
    expect(dialog.textContent).toContain("original"); expect(dialog.textContent).toContain("propuesto");
    expect(runTool.mock.calls.filter((call) => call[1] === "write_file")).toHaveLength(writes);
    fireEvent.click(within(dialog).getByRole("button", { name: "Guardar" }));
    expect(runTool.mock.calls.filter((call) => call[1] === "write_file")).toHaveLength(writes + 1);
  });
});
