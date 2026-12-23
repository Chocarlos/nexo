import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import "../i18n";
import { MemoryScreen } from "../memory/MemoryScreen";
import { disposeInstructionsOperations, useInstructionsStore } from "../memory/instructionsState";
import { useNexoStore } from "../store";
import { FileViewer } from "./FileViewer";

const summary: ConversationSummary = {
  conversation_id: "c-memory", title: "Proyecto de prueba", project_id: null,
  primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
  model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
const handlers = new Set<(event: BridgeEvent) => void>();
let runTool: ReturnType<typeof vi.fn<NexoBridgeApi["runTool"]>>;
let sequence: number;

function emit(event: BridgeEvent): void {
  act(() => {
    // El armazón recibe los eventos antes que el flujo local de Memoria.
    useNexoStore.getState().applyEvent(event);
    for (const handler of [...handlers]) handler(event);
  });
}

function finishTool(name: string, result: Record<string, unknown>): void {
  sequence += 1;
  const callIndex = runTool.mock.calls.map((call) => call[1]).lastIndexOf(name);
  const call = runTool.mock.calls[callIndex];
  const id = call?.[6] ?? runTool.mock.results[callIndex]?.value;
  expect(typeof id).toBe("string");
  const operationId = `tool:${name}-${sequence}`;
  emit({ type: "ack", conversation_id: summary.conversation_id, id, operation_id: operationId });
  emit({ type: "runtime.status", conversation_id: summary.conversation_id, status: "running", operation_id: operationId });
  emit({ type: "tool.result", conversation_id: summary.conversation_id, id, name, result });
  emit({ type: "runtime.status", conversation_id: summary.conversation_id, status: "idle", operation_id: operationId });
}

function externalTool(name: string, result: Record<string, unknown>): void {
  emit({ type: "tool.result", conversation_id: summary.conversation_id, id: `external-${++sequence}`, name, result });
}

function openMemoryDocument(content = "# Instrucciones reales\n"): void {
  fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
  fireEvent.click(screen.getByRole("button", { name: "Buscar NEXO.md" }));
  finishTool("search_files", { status: "ok", artifacts: { results: [{ path: "NEXO.md" }] } });
  expect(runTool).toHaveBeenLastCalledWith(summary.conversation_id, "read_file", { path: "NEXO.md", max_chars: 200_000 }, undefined, undefined, undefined, expect.any(String));
  finishTool("read_file", { status: "ok", output: content, artifacts: { path: "NEXO.md", extractor: "text" } });
}

function Surface({ memory = true }: { memory?: boolean }) {
  return <>{memory ? <MemoryScreen /> : <p>Otra pantalla</p>}<FileViewer /></>;
}

/** Resultado de la lectura pedida con openFile: lleva el id propio que el visor envio. */
function finishOpen(result: Record<string, unknown>): void {
  const id = runTool.mock.calls[runTool.mock.calls.length - 1][6] as string;
  emit({ type: "tool.result", conversation_id: summary.conversation_id, id, name: "read_file", result });
}

beforeEach(() => {
  disposeInstructionsOperations();
  sequence = 0;
  handlers.clear();
  runTool = vi.fn((_id, _name, _args, _approved, _approvalId, _token, requestId) => requestId ?? crypto.randomUUID());
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    runTool,
    onEvent: (handler) => { handlers.add(handler); return () => { handlers.delete(handler); }; },
    onSidecarState: () => () => undefined,
  };
  useNexoStore.setState({
    sidecarState: "ready", activeConversationId: null, activeFile: null,
    conversationOrder: [], conversationsById: {}, conversationTombstones: {},
    messages: [], toasts: [], logs: [],
  });
  useInstructionsStore.setState({ documents: {} });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: summary.conversation_id, conversations: [summary] });
});

afterEach(() => {
  cleanup();
  disposeInstructionsOperations();
  useInstructionsStore.setState({ documents: {} });
  useNexoStore.setState({ activeFile: null });
  handlers.clear();
  delete (window as unknown as { nexo?: unknown }).nexo;
});

describe("propiedad del editor de NEXO.md (A13)", () => {
  it("la lectura desde Memoria no monta un segundo editor global", () => {
    render(<Surface />);
    openMemoryDocument();

    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("# Instrucciones reales\n");
    expect(screen.queryByRole("region", { name: "Editor de archivo" })).toBeNull();
    expect(screen.getByRole("button", { name: "Editar" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Guardar" })).toBeNull();
  });

  it("cerrar un editor global de otro archivo conserva las instrucciones y su confirmación", () => {
    render(<Surface />);
    openMemoryDocument("Reglas originales");
    externalTool("search_files", { status: "ok", artifacts: { results: [{ path: "otro.txt" }] } });
    act(() => useNexoStore.getState().openFile("otro.txt"));
    finishOpen({ status: "ok", output: "Archivo ajeno", artifacts: { path: "otro.txt", extractor: "text" } });

    const globalEditor = screen.getByRole("region", { name: "Editor de archivo" });
    fireEvent.click(within(globalEditor).getByRole("button", { name: "Cerrar archivo" }));
    expect(screen.queryByRole("region", { name: "Editor de archivo" })).toBeNull();
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("Reglas originales");

    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "Reglas propuestas" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar cambios…" }));
    const confirmation = screen.getByRole("alertdialog", { name: "¿Guardar NEXO.md?" });
    expect(confirmation.textContent).toContain("Reglas originales");
    expect(confirmation.textContent).toContain("Reglas propuestas");
    expect(runTool.mock.calls.some((call) => call[1] === "write_file")).toBe(false);
    fireEvent.click(within(confirmation).getByRole("button", { name: "Guardar" }));
    expect(runTool).toHaveBeenLastCalledWith(summary.conversation_id, "write_file", { path: "NEXO.md", content: "Reglas propuestas" }, undefined, undefined, undefined, expect.any(String));
  });

  it("salir de Memoria conserva el borrador sin ofrecer un guardado global que omita la confirmación", () => {
    const view = render(<Surface />);
    openMemoryDocument("Reglas originales");
    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "Borrador pendiente" } });

    view.rerender(<Surface memory={false} />);
    expect(screen.queryByRole("region", { name: "Editor de archivo" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Guardar" })).toBeNull();
    expect(runTool.mock.calls.some((call) => call[1] === "write_file")).toBe(false);

    view.rerender(<Surface />);
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("Borrador pendiente");
    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.click(screen.getByRole("button", { name: "Guardar cambios…" }));
    expect(screen.getByRole("alertdialog", { name: "¿Guardar NEXO.md?" })).toBeTruthy();
    expect(runTool.mock.calls.some((call) => call[1] === "write_file")).toBe(false);
  });
});

describe("editor global para otros orígenes (revisión A13)", () => {
  it("abrir NEXO.md desde un enlace del chat sigue mostrando el editor global aunque Memoria lo haya leído", () => {
    render(<Surface />);
    openMemoryDocument("Reglas");
    expect(screen.queryByRole("region", { name: "Editor de archivo" })).toBeNull();

    act(() => useNexoStore.getState().openFile("NEXO.md"));
    expect(runTool).toHaveBeenLastCalledWith(summary.conversation_id, "read_file", { path: "NEXO.md", max_chars: 200_000 }, undefined, undefined, undefined, expect.stringMatching(/^desktop-file-read-/));
    finishOpen({ status: "ok", output: "Reglas", artifacts: { path: "NEXO.md", extractor: "text" } });
    expect(screen.getByRole("region", { name: "Editor de archivo" })).toBeTruthy();
  });

  it("leer NEXO.md desde Memoria no sustituye un borrador abierto en el editor global", () => {
    render(<Surface />);
    externalTool("search_files", { status: "ok", artifacts: { results: [{ path: "otro.txt" }] } });
    act(() => useNexoStore.getState().openFile("otro.txt"));
    finishOpen({ status: "ok", output: "Archivo ajeno", artifacts: { path: "otro.txt", extractor: "text" } });
    const globalEditor = screen.getByRole("region", { name: "Editor de archivo" });
    fireEvent.change(within(globalEditor).getByRole("textbox"), { target: { value: "Borrador ajeno" } });

    openMemoryDocument("Reglas");
    const stillGlobal = screen.getByRole("region", { name: "Editor de archivo" });
    expect((within(stillGlobal).getByRole("textbox") as HTMLTextAreaElement).value).toBe("Borrador ajeno");
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("Reglas");
  });
});

describe("jerarquía de instrucciones (A16)", () => {
  it("presenta una sola cabecera de Instrucciones del proyecto antes y después de leer", () => {
    render(<Surface />);
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    expect(screen.getAllByRole("heading", { name: "Instrucciones del proyecto" })).toHaveLength(1);
    openMemoryDocument();
    expect(screen.getAllByRole("heading", { name: "Instrucciones del proyecto" })).toHaveLength(1);
  });
});
