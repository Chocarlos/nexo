import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { activitiesAfter, MemoryScreen, pickNexoFile } from "./MemoryScreen";
import type { MemorySnapshot } from "./types";
import { disposeInstructionsOperations, useInstructionsStore } from "./instructionsState";

const summary: ConversationSummary = {
  conversation_id: "c1", title: "C1", project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
const handlers = new Set<(event: BridgeEvent) => void>();
let request: { id: string; operationId: string };
let sequence: number;
function emit(event: BridgeEvent): void {
  useNexoStore.getState().applyEvent(event);
  for (const handler of [...handlers]) handler(event);
}
const apply = (event: BridgeEvent) => act(() => {
  emit(event);
  if (event.type === "tool.result") emit({ type: "runtime.status", conversation_id: "c1", operation_id: request.operationId,
    status: event.result.requires_approval === true ? "awaiting_approval" : event.result.status === "cancelled" ? "interrupted" : "idle" });
});
const toolResult = (name: string, result: Record<string, unknown>): BridgeEvent => ({ type: "tool.result", conversation_id: "c1", id: request?.id ?? "desktop-tool-old", name, result, ...(result.requires_approval === true ? { turn_id: request.operationId } : {}) });
let runTool: ReturnType<typeof vi.fn>;

function withConversation(): void {
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary], active_conversation_id: "c1" });
}

async function openNexo(content = "# Reglas\n"): Promise<void> {
  fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
  fireEvent.click(screen.getByRole("button", { name: "Buscar NEXO.md" }));
  await apply(toolResult("search_files", { status: "ok", artifacts: { results: [{ path: "docs/old/NEXO.md" }, { path: "NEXO.md" }] } }));
  expect(runTool).toHaveBeenLastCalledWith("c1", "read_file", { path: "NEXO.md", max_chars: 200_000 }, undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
  await apply(toolResult("read_file", { status: "ok", output: content, artifacts: { path: "NEXO.md", extractor: "text" } }));
}

beforeEach(() => {
  disposeInstructionsOperations();
  useInstructionsStore.setState({ documents: {} });
  handlers.clear();
  sequence = 0;
  runTool = vi.fn((...args: unknown[]) => {
    sequence += 1;
    request = { id: String(args[6]), operationId: `tool:test-${sequence}` };
    emit({ type: "ack", conversation_id: "c1", id: request.id, operation_id: request.operationId });
    emit({ type: "runtime.status", conversation_id: "c1", status: "running", operation_id: request.operationId });
  });
  (window as unknown as { nexo: unknown }).nexo = {
    runTool,
    onEvent: (handler: (event: BridgeEvent) => void) => { handlers.add(handler); return () => { handlers.delete(handler); }; },
    onSidecarState: () => () => undefined,
  };
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {} });
});
afterEach(() => {
  cleanup();
  disposeInstructionsOperations();
  useInstructionsStore.setState({ documents: {} });
  delete (window as unknown as { nexo?: unknown }).nexo;
});

describe("MemoryScreen", () => {
  it("muestra ausencia honesta de datos no expuestos por el bridge", () => {
    render(<MemoryScreen />);
    expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
    expect(screen.queryByText(/1\.?052|8\.?931/u)).toBeNull();
    for (const name of ["Riesgo aprendido por módulo", "Auto Dream", "Índice local y RAG"]) {
      fireEvent.click(screen.getByRole("button", { name }));
      expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
    }
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    expect(screen.getByText("Abre una conversación con un proyecto para consultar sus archivos.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Buscar NEXO.md" })).toBeNull();
  });

  it("acepta un snapshot inyectado sin convertirlo en dato de producción", () => {
    const snapshot: MemorySnapshot = { operational: { repairs: [{ title: "Patrón real", detail: "Detalle", confidence: 0.8, observations: 3 }] }, risk: [{ module: "nexo/x.py", score: 30 }] };
    render(<MemoryScreen snapshot={snapshot} />);
    expect(screen.getByText("Patrón real")).toBeTruthy();
    expect(screen.getByText("Confianza: 80 % · 3 observaciones")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Riesgo aprendido por módulo" }));
    expect(screen.getByRole("progressbar", { name: "Riesgo de nexo/x.py" })).toBeTruthy();
  });

  it("busca NEXO.md solo tras la acción explícita y abre el de la raíz", async () => {
    withConversation();
    render(<MemoryScreen />);
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    expect(runTool).not.toHaveBeenCalled();
    await openNexo("# Reglas del proyecto\n");
    expect(runTool).toHaveBeenCalledWith("c1", "search_files", expect.objectContaining({ query: "NEXO.md" }), undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("# Reglas del proyecto\n");
  });

  it("un resultado de búsqueda anterior no se confunde con la respuesta nueva", async () => {
    withConversation();
    useNexoStore.getState().applyEvent(toolResult("search_files", { status: "ok", artifacts: { results: [{ path: "src/App.tsx" }] } }));
    render(<MemoryScreen />);
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    fireEvent.click(screen.getByRole("button", { name: "Buscar NEXO.md" }));
    expect(screen.queryByText("No se encontró NEXO.md entre los archivos autorizados.")).toBeNull();
    expect(screen.getByRole("button", { name: "Buscando…" })).toBeTruthy();
    await apply(toolResult("search_files", { status: "ok", artifacts: { results: [] } }));
    expect(screen.getByText("No se encontró NEXO.md entre los archivos autorizados.")).toBeTruthy();
  });

  it("si la búsqueda vuelve bloqueada no se queda buscando para siempre", async () => {
    withConversation();
    render(<MemoryScreen />);
    fireEvent.click(screen.getByRole("button", { name: "NEXO.md" }));
    fireEvent.click(screen.getByRole("button", { name: "Buscar NEXO.md" }));
    await apply(toolResult("search_files", { status: "blocked", blocked_reason: "scope" }));
    expect(screen.getByText(/búsqueda de archivos no está disponible/u)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reintentar" })).toBeTruthy();
  });

  it("guardar exige confirmación danger y refleja la aprobación pendiente y el éxito", async () => {
    withConversation();
    render(<MemoryScreen />);
    await openNexo("# Reglas\n");
    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "# Reglas nuevas\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar cambios…" }));
    expect(runTool.mock.calls.filter((call) => call[1] === "write_file")).toHaveLength(0);
    const dialog = screen.getByRole("alertdialog", { name: "¿Guardar NEXO.md?" });
    expect(dialog.textContent).toContain("# Reglas nuevas");
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    expect(runTool).toHaveBeenCalledWith("c1", "write_file", { path: "NEXO.md", content: "# Reglas nuevas\n" }, undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
    expect(screen.getByText("Guardando…")).toBeTruthy();
    await apply(toolResult("write_file", { status: "blocked", requires_approval: true, approval_id: "approval-1", blocked_reason: "approval_required" }));
    expect(screen.getByText(/pide aprobación para escribir NEXO.md/u)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Revisar aprobación" }));
    fireEvent.click(screen.getByRole("button", { name: "Autorizar escritura" }));
    await apply(toolResult("write_file", { status: "ok" }));
    expect(screen.getByText("Guardado")).toBeTruthy();
    expect(useInstructionsStore.getState().documents.c1.file?.originalContent).toBe("# Reglas nuevas\n");
  });

  it("un fallo al guardar se anuncia con role=alert", async () => {
    withConversation();
    render(<MemoryScreen />);
    await openNexo();
    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar cambios…" }));
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    await apply(toolResult("write_file", { status: "failed", blocked_reason: "disk_full" }));
    expect(screen.getByRole("alert").textContent).toBe("No se pudo guardar NEXO.md. disk_full");
  });

  it("cancelar la edición descarta los cambios sin escribir", async () => {
    withConversation();
    render(<MemoryScreen />);
    await openNexo("original");
    fireEvent.click(screen.getByRole("button", { name: "Editar" }));
    fireEvent.change(screen.getByLabelText("Contenido de NEXO.md"), { target: { value: "otro" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(screen.getByLabelText("Contenido de NEXO.md").textContent).toBe("original");
    expect(runTool.mock.calls.filter((call) => call[1] === "write_file")).toHaveLength(0);
  });
});

describe("helpers de MemoryScreen", () => {
  it("pickNexoFile prefiere el NEXO.md menos profundo y acepta rutas Windows", () => {
    expect(pickNexoFile(["a/b/NEXO.md", "src\\x.ts", "a\\nexo.md"])).toBe("a\\nexo.md");
    expect(pickNexoFile(["README.md"])).toBeNull();
  });

  it("activitiesAfter devuelve solo lo posterior al marcador", () => {
    const list = [{ id: "1", kind: "k", payload: {}, createdAt: 0 }, { id: "2", kind: "k", payload: {}, createdAt: 0 }];
    expect(activitiesAfter(list, "1").map((a) => a.id)).toEqual(["2"]);
    expect(activitiesAfter(list, null)).toHaveLength(2);
    expect(activitiesAfter(list, "rotado")).toHaveLength(2);
  });
});

describe("reglas de la pantalla Memoria", () => {
  const read = (path: string) => readFileSync(resolve(process.cwd(), path), "utf8").replace(/\r\n/g, "\n");

  it("la pantalla real no importa datos de demostración", () => {
    expect(read("src/renderer/memory/MemoryScreen.tsx")).not.toMatch(/from\s+["'][^"']*demo/u);
  });

  it("el CSS usa solo tokens y no anima propiedades de layout", () => {
    const css = read("src/renderer/memory/memory.css").replace(/\/\*[\s\S]*?\*\//gu, "");
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/iu);
    expect(css).not.toMatch(/transition:|animation/u);
  });
});
