import "../i18n";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { FILE_SAVE_TIMEOUT_MS, useNexoStore, type ActiveFile } from "../store";
import { useUiStore } from "../uiStore";
import { FileViewer } from "./FileViewer";
import { buildLineDiff } from "./lineDiff";

const ID = "c-files";
const summary: ConversationSummary = {
  conversation_id: ID, title: "Archivos", project_id: null, primary_working_directory: null,
  permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
  queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
let runTool: ReturnType<typeof vi.fn<NexoBridgeApi["runTool"]>>;
let cancel: ReturnType<typeof vi.fn<NexoBridgeApi["cancel"]>>;

const emit = (event: BridgeEvent): void => act(() => useNexoStore.getState().applyEvent(event));
const file = (over: Partial<ActiveFile> = {}): ActiveFile => ({ path: "C:/repo/src/a.txt", originalContent: "uno\n", content: "uno\n", saving: false, editable: true, extractor: "text", ...over });
function setFile(next: ActiveFile | null, authorized: string[] = ["C:/repo/src/a.txt"]): void {
  act(() => useNexoStore.setState((state) => ({
    activeFile: next,
    conversationsById: { ...state.conversationsById, [ID]: { ...state.conversationsById[ID], activeFile: next, authorizedPaths: authorized } },
  })));
}
const lastRequestId = (): string => runTool.mock.calls[runTool.mock.calls.length - 1][6] as string;
const editor = (): HTMLTextAreaElement => screen.getByRole("textbox", { name: "Contenido de C:/repo/src/a.txt" }) as HTMLTextAreaElement;
const button = (name: string): HTMLButtonElement => screen.getByRole("button", { name }) as HTMLButtonElement;

beforeEach(() => {
  runTool = vi.fn();
  cancel = vi.fn();
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { runTool, cancel };
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, activeFile: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], toasts: [] });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: ID, conversations: [summary] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  delete (window as unknown as { nexo?: unknown }).nexo;
});

describe("FileViewer", () => {
  it("sin archivo abierto explica como abrir uno", () => {
    render(<FileViewer />);
    expect(screen.getByText("Ningún archivo abierto")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Editor de archivo" })).toBeNull();
  });

  it("muestra una vista extraida de solo lectura sin Guardar ni revelar la ruta", () => {
    setFile(file({ path: "C:\\privado\\informe.pdf", editable: false, extractor: "pdf" }), ["C:\\privado\\informe.pdf"]);
    render(<FileViewer />);
    const region = screen.getByRole("region", { name: "Editor de archivo" });
    expect(within(region).getByText("informe.pdf")).toBeTruthy();
    expect(within(region).getByText("Solo lectura · vista extraída (pdf)")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Guardar" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mostrar en carpeta" })).toBeNull();
  });

  it("solo habilita Guardar con cambios y ensena el diff real antes de guardar", () => {
    setFile(file());
    render(<FileViewer />);
    expect(button("Guardar").disabled).toBe(true);
    fireEvent.change(editor(), { target: { value: "uno\ndos\n" } });
    expect(screen.getByText("Cambios sin guardar")).toBeTruthy();
    expect(button("Guardar").disabled).toBe(false);
    fireEvent.click(button("Ver cambios"));
    expect(screen.getByRole("button", { name: "Ocultar cambios" }).getAttribute("aria-expanded")).toBe("true");
    expect(document.querySelector(".fv-changes")?.textContent).toContain("dos");
    fireEvent.click(button("Descartar"));
    expect(editor().value).toBe("uno\n");
  });

  it("guarda con un id propio y solo anuncia Guardado con tool.result ok de ese id", () => {
    setFile(file());
    render(<FileViewer />);
    fireEvent.change(editor(), { target: { value: "nuevo\n" } });
    fireEvent.click(button("Guardar"));
    expect(runTool).toHaveBeenLastCalledWith(ID, "write_file", { path: "C:/repo/src/a.txt", content: "nuevo\n" }, undefined, undefined, undefined, expect.stringMatching(/^desktop-file-/));
    expect(screen.getAllByText("Guardando…").length).toBeGreaterThan(0);
    expect(editor().readOnly).toBe(true);
    // Un write_file ajeno (otro id) no cuenta como guardado.
    emit({ type: "tool.result", conversation_id: ID, id: "otro", name: "write_file", result: { status: "ok" } });
    expect(screen.queryByText("Guardado")).toBeNull();
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), name: "write_file", result: { status: "ok" } });
    expect(screen.getByText("Guardado")).toBeTruthy();
    expect(useNexoStore.getState().activeFile?.originalContent).toBe("nuevo\n");
    expect(button("Guardar").disabled).toBe(true);
  });

  it("Ctrl+S en el editor guarda", () => {
    setFile(file({ content: "cambio\n" }));
    render(<FileViewer />);
    fireEvent.keyDown(editor(), { key: "s", ctrlKey: true });
    expect(runTool).toHaveBeenLastCalledWith(ID, "write_file", { path: "C:/repo/src/a.txt", content: "cambio\n" }, undefined, undefined, undefined, expect.any(String));
  });

  it("un guardado que pide aprobacion se decide aqui y escribe lo que ensena el diff", () => {
    setFile(file({ content: "propuesto\n" }));
    render(<FileViewer />);
    fireEvent.click(button("Guardar"));
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), turn_id: "t-ok", name: "write_file", result: { status: "awaiting_approval", requires_approval: true, approval_id: "ap-1" } });
    const group = screen.getByRole("group", { name: "Guardar a.txt necesita tu aprobación" });
    expect(editor().readOnly).toBe(true);
    expect(document.querySelector(".fv-changes")?.textContent).toContain("propuesto");
    fireEvent.click(within(group).getByRole("button", { name: "Aprobar y guardar" }));
    expect(runTool).toHaveBeenLastCalledWith(ID, "write_file", { path: "C:/repo/src/a.txt", content: "propuesto\n" }, "ap-1", undefined, "t-ok", expect.stringMatching(/^desktop-file-/));
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), name: "write_file", result: { status: "ok" } });
    expect(screen.getByText("Guardado")).toBeTruthy();
  });

  it("la aprobacion estricta exige reteclear el token", () => {
    setFile(file({ content: "x\n" }));
    render(<FileViewer />);
    fireEvent.click(button("Guardar"));
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), turn_id: "t-s", name: "write_file", result: { requires_approval: true, approval_id: "ap-s", confirm_strict: true, confirmation_token: "ESCRIBIR" } });
    const approve = button("Aprobar y guardar");
    expect(approve.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Escribe ESCRIBIR para confirmar"), { target: { value: "ESCRIBIR" } });
    expect(approve.disabled).toBe(false);
    fireEvent.click(approve);
    expect(runTool).toHaveBeenLastCalledWith(ID, "write_file", { path: "C:/repo/src/a.txt", content: "x\n" }, "ap-s", "ESCRIBIR", "t-s", expect.any(String));
  });

  it("cancelar la aprobacion avisa al runtime y conserva el borrador", () => {
    setFile(file({ content: "borrador\n" }));
    render(<FileViewer />);
    fireEvent.click(button("Guardar"));
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), turn_id: "t-c", name: "write_file", result: { requires_approval: true, approval_id: "ap-c" } });
    fireEvent.click(button("Cancelar"));
    expect(cancel).toHaveBeenCalledWith(ID, "t-c");
    expect(screen.getByText("Guardado cancelado; el borrador sigue aquí.")).toBeTruthy();
    expect(editor().value).toBe("borrador\n");
    expect(editor().readOnly).toBe(false);
  });

  it("busy del guardado se queda en el visor: no toca el chat", () => {
    setFile(file({ content: "b\n" }));
    act(() => useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, [ID]: { ...state.conversationsById[ID], sendPending: true } } })));
    render(<FileViewer />);
    fireEvent.click(button("Guardar"));
    emit({ type: "busy", conversation_id: ID, id: lastRequestId() });
    expect(screen.getByText("Nexo está ocupado en esta conversación; vuelve a guardar cuando termine.")).toBeTruthy();
    const conversation = useNexoStore.getState().conversationsById[ID];
    expect(conversation.sendPending).toBe(true);
    expect(conversation.messages).toHaveLength(0);
  });

  it("sin respuesta a tiempo no da por guardado y conserva el borrador", () => {
    vi.useFakeTimers();
    setFile(file({ content: "t\n" }));
    render(<FileViewer />);
    fireEvent.click(button("Guardar"));
    act(() => { vi.advanceTimersByTime(FILE_SAVE_TIMEOUT_MS + 1); });
    expect(screen.getByText(/No consta que se haya guardado/)).toBeTruthy();
    expect(useNexoStore.getState().activeFile?.originalContent).toBe("uno\n");
    expect(button("Guardar").disabled).toBe(false);
  });

  it("cerrar con cambios sin guardar pide confirmacion", () => {
    setFile(file({ content: "sucio\n" }));
    render(<FileViewer />);
    fireEvent.click(button("Cerrar archivo"));
    const dialog = screen.getByRole("alertdialog", { name: "¿Cerrar sin guardar?" });
    expect(useNexoStore.getState().activeFile).not.toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cerrar sin guardar" }));
    expect(useNexoStore.getState().activeFile).toBeNull();
  });
});

describe("apertura con openFile", () => {
  it("abre la pestana Archivos, muestra Abriendo y solo acepta la lectura con su id", () => {
    setFile(null, ["C:/repo/b.ts"]);
    render(<FileViewer />);
    act(() => useNexoStore.getState().openFile("C:/repo/b.ts"));
    expect(useUiStore.getState().panelTab).toBe("files");
    expect(runTool).toHaveBeenLastCalledWith(ID, "read_file", { path: "C:/repo/b.ts", max_chars: 200_000 }, undefined, undefined, undefined, expect.stringMatching(/^desktop-file-read-/));
    expect(screen.getByText("Abriendo b.ts…")).toBeTruthy();
    // Un read_file ajeno de la misma ruta no abre el visor.
    emit({ type: "tool.result", conversation_id: ID, id: "desktop-tool-ajeno", name: "read_file", result: { status: "ok", output: "ajeno", artifacts: { path: "C:/repo/b.ts", extractor: "text" } } });
    expect(useNexoStore.getState().activeFile).toBeNull();
    emit({ type: "tool.result", conversation_id: ID, id: lastRequestId(), name: "read_file", result: { status: "ok", output: "export {}\n", artifacts: { path: "C:/repo/b.ts", extractor: "text" } } });
    expect((screen.getByRole("textbox", { name: "Contenido de C:/repo/b.ts" }) as HTMLTextAreaElement).value).toBe("export {}\n");
  });

  it("si la lectura falla lo dice en vez de quedarse esperando", () => {
    setFile(null, ["C:/repo/c.ts"]);
    render(<FileViewer />);
    act(() => useNexoStore.getState().openFile("C:/repo/c.ts"));
    emit({ type: "error", conversation_id: ID, id: lastRequestId(), message: "fuera del workspace" });
    expect(screen.getByRole("alert").textContent).toBe("No se pudo abrir c.ts. fuera del workspace");
    expect(useNexoStore.getState().conversationsById[ID].messages).toHaveLength(0);
  });

  it("no pisa un borrador sin guardar al abrir otro archivo", () => {
    setFile(file({ content: "pendiente\n" }), ["C:/repo/src/a.txt", "C:/repo/otro.ts"]);
    act(() => useNexoStore.getState().openFile("C:/repo/otro.ts"));
    expect(runTool).not.toHaveBeenCalled();
    expect(useNexoStore.getState().toasts.at(-1)?.text).toBe("Guarda o descarta los cambios de a.txt antes de abrir otro archivo.");
  });
});

describe("buildLineDiff", () => {
  it("cuenta altas y bajas reales y conserva el contexto", () => {
    const diff = buildLineDiff("a.ts", "a\nb\nc\n", "a\nB\nc\nd\n");
    expect(diff.additions).toBe(2);
    expect(diff.deletions).toBe(1);
    expect(diff.hunks[0].lines.map((line) => `${line.kind}:${line.text}`)).toEqual(["ctx:a", "del:b", "add:B", "ctx:c", "add:d"]);
  });

  it("ignora diferencias de fin de linea CRLF", () => {
    expect(buildLineDiff("a.ts", "a\r\nb\r\n", "a\nb\n").additions).toBe(0);
  });
});
