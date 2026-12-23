import "../i18n";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { RuntimeGraphScreen } from "./RuntimeGraphScreen";
import * as downloads from "./exportFile";
import { useComposerBus } from "../components/composerBus";
import { selectPanelShown, useUiStore } from "../uiStore";
import { setLanguage } from "../i18n";

const listeners = new Set<(event: BridgeEvent) => void>();
const request = vi.fn<NexoBridgeApi["requestGraph"] extends infer T ? NonNullable<T> : never>();
const tool = vi.fn<NexoBridgeApi["runTool"]>();
function emit(snapshot: Record<string, unknown>, call = request.mock.lastCall!) {
  act(() => { for (const listener of listeners) listener({ type: "graph.snapshot", conversation_id: call[0], id: call[3], snapshot }); });
}
const snapshot = (path: string) => ({ available: true, ready: true, nodes: [{ id: path, path, name: path, kind: "module", riskScore: 0.3 }], edges: [], communities: [] });

beforeEach(() => {
  vi.spyOn(downloads, "downloadJson").mockReturnValue(true);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
  listeners.clear(); request.mockReset(); tool.mockReset();
  tool.mockImplementation((_id, _name, _args, _approved, _approvalId, _token, requestId) => requestId!);
  request.mockImplementation((_id, _kind, _args, requestId) => requestId!);
  localStorage.clear();
  useComposerBus.setState({ request: null, drafts: {} });
  useUiStore.setState({ route: "graph", panelOpen: false });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestGraph: request,
    runTool: tool,
    onEvent: (listener) => { listeners.add(listener); return () => listeners.delete(listener); },
    onSidecarState: () => () => {},
  };
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: "a", conversationsById: {}, capabilities: { features: { code_graph: 1 } } });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [{
    conversation_id: "a", title: "A", project_id: null, primary_working_directory: null,
    permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
    queued_position: null, created_at: "", updated_at: "", archived_at: null,
  }] });
});
afterEach(() => { cleanup(); setLanguage("es"); vi.restoreAllMocks(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Grafo conectado al runtime", () => {
  it("pregunta con la seleccion actual y presenta hechos localizados con su limite", async () => {
    setLanguage("en");
    render(<RuntimeGraphScreen />); emit(snapshot("dependency.py"));
    fireEvent.click(await screen.findByRole("option", { name: /dependency.py/ }));
    fireEvent.change(screen.getByLabelText("Ask the graph"), { target: { value: "what breaks?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    const call = request.mock.lastCall!;
    expect(call[1]).toBe("graph.ask");
    expect(call[2]).toEqual({ question: "what breaks?", selected_id: "dependency.py" });
    act(() => { for (const listener of listeners) listener({ type: "graph.answer", conversation_id: call[0], id: call[3], answer: {
      kind: "impact", text: "Texto fallback del servidor", values: { path: "dependency.py", dependents: 2, risk: 1, tests: 3 }, nodeIds: ["dependency.py"], usesModel: false, truncated: true,
    } }); });
    expect(await screen.findByText("Impact of dependency.py: 2 directly dependent files, 1 with transitive risk and 3 affected test files.")).toBeTruthy();
    expect(screen.getByText("Local graph query; no model was called.")).toBeTruthy();
    expect(screen.getByText("Bounded answer: the graph or references may be incomplete.")).toBeTruthy();
    expect(screen.queryByText("Texto fallback del servidor")).toBeNull();
  });
  it("una respuesta a una pregunta vieja no aparece en la nueva conversacion", async () => {
    render(<RuntimeGraphScreen />); emit(snapshot("a.py"));
    fireEvent.change(await screen.findByLabelText("Pregunta al grafo"), { target: { value: "a.py" } });
    fireEvent.click(screen.getByRole("button", { name: "Preguntar" }));
    const old = request.mock.lastCall!;
    act(() => {
      useNexoStore.setState({ activeConversationId: "b" });
      for (const listener of listeners) listener({ type: "graph.answer", conversation_id: old[0], id: old[3], answer: { text: "PRIVATE-OLD", nodeIds: [] } });
    });
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByText("PRIVATE-OLD")).toBeNull();
  });
  it("abre desde el control visible usando la lectura real y muestra el panel de archivos", async () => {
    render(<RuntimeGraphScreen />); emit(snapshot("a.py"));
    fireEvent.click(await screen.findByRole("option", { name: /a.py/ }));
    fireEvent.click(screen.getByRole("button", { name: "Abrir archivo" }));
    const call = tool.mock.lastCall!;
    expect(call[1]).toBe("read_file"); expect(call[2]).toMatchObject({ path: "a.py" });
    expect(useNexoStore.getState().activeFile).toBeNull();
    act(() => { for (const listener of listeners) listener({ type: "tool.result", conversation_id: call[0], id: call[6], name: call[1], result: { status: "ok", output: "real source", artifacts: { path: "a.py", extractor: "text" } } }); });
    await waitFor(() => expect(useNexoStore.getState().activeFile?.content).toBe("real source"));
    expect(useUiStore.getState()).toMatchObject({ route: "conversation", panelTab: "files" });
    expect(selectPanelShown(useUiStore.getState())).toBe(true);
    expect(await screen.findByText("Archivo abierto.")).toBeTruthy();
    expect(screen.queryByText("Los tests seleccionados pasaron.")).toBeNull();
  });
  it("usar contexto incorpora contenido en borrador sin enviar chat", async () => {
    render(<RuntimeGraphScreen />); emit(snapshot("a.py"));
    fireEvent.click(await screen.findByRole("option", { name: /a.py/ }));
    fireEvent.click(screen.getByRole("button", { name: "Usar como contexto" }));
    const call = tool.mock.lastCall!;
    act(() => { for (const listener of listeners) listener({ type: "tool.result", conversation_id: call[0], id: call[6], name: call[1], result: { status: "ok", output: "source in draft", artifacts: { path: "a.py", extractor: "text" } } }); });
    await waitFor(() => expect(useComposerBus.getState().request?.text).toContain("source in draft"));
    expect(useComposerBus.getState().request?.scope).toBe(JSON.stringify(["a", null, null]));
    expect(tool).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("Contenido añadido al borrador; aún no se ha enviado.")).toBeTruthy();
  });
  it("el control de tests pide archivos concretos y muestra aprobacion sin fingir exito", async () => {
    render(<RuntimeGraphScreen />);
    emit({ ...snapshot("a.py"), nodes: [...snapshot("a.py").nodes, ...snapshot("tests/test_a.py").nodes], edges: [{ src: "a.py", dst: "tests/test_a.py", kind: "tested_by" }] });
    fireEvent.click(await screen.findByRole("option", { name: /^a.py/ }));
    fireEvent.click(screen.getByRole("button", { name: /Ejecutar sus/ }));
    const call = tool.mock.lastCall!;
    expect(call[1]).toBe("run_tests"); expect(call[2]).toEqual({ paths: ["tests/test_a.py"] });
    act(() => { for (const listener of listeners) listener({ type: "tool.result", conversation_id: call[0], id: call[6], name: call[1], result: { status: "blocked", requires_approval: true } }); });
    expect(await screen.findByText("La ejecución espera aprobación. Revisa la bandeja de aprobaciones.")).toBeTruthy();
    expect(screen.queryByText("Los tests seleccionados pasaron.")).toBeNull();
    expect(tool).toHaveBeenCalledTimes(1);
  });
  it("consulta impacto real y conserva sus totales aunque la lista este acotada", async () => {
    render(<RuntimeGraphScreen />);
    emit(snapshot("dependency.py"));
    fireEvent.click(await screen.findByRole("option", { name: /dependency.py/ }));
    const call = request.mock.lastCall!;
    expect(call[1]).toBe("graph.impact");
    expect(call[2]).toEqual({ paths: ["dependency.py"] });
    act(() => { for (const listener of listeners) listener({ type: "graph.impact.result", conversation_id: call[0], id: call[3], impact: {
      available: true, ready: true, impact: { changed_paths: ["dependency.py"], direct_dependents: ["outside-snapshot.py"], direct_dependents_count: 23,
        transitive_risk: [], transitive_risk_count: 0, affected_tests: ["tests/test_dependency.py"], affected_tests_count: 1,
        recommendation: "Revisar dependientes", truncated: true },
    } }); });
    const panel = screen.getByRole("region", { name: "Impacto calculado por el runtime" });
    expect(await within(panel).findByText("outside-snapshot.py")).toBeTruthy();
    expect(within(panel).getByText("Mostrando 1 de 23 archivos.")).toBeTruthy();
    expect(within(panel).getByText("tests/test_dependency.py")).toBeTruthy();
    expect(within(panel).getByText("El análisis de impacto está acotado.")).toBeTruthy();
  });
  it("busy de impacto permite reintentar sin perder el grafo", async () => {
    render(<RuntimeGraphScreen />);
    emit(snapshot("a.py"));
    fireEvent.click(await screen.findByRole("option", { name: /a.py/ }));
    const call = request.mock.lastCall!;
    act(() => { for (const listener of listeners) listener({ type: "busy", conversation_id: call[0], id: call[3] }); });
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "No se pudo consultar el impacto. Puedes reintentar.");
    expect(screen.getByRole("option", { name: /a.py/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(request.mock.lastCall?.[1]).toBe("graph.impact");
    expect(request.mock.lastCall?.[3]).not.toBe(call[3]);
  });
  it("exporta el subgrafo confirmado por el runtime, incluido un vecino fuera del snapshot", async () => {
    render(<RuntimeGraphScreen />);
    emit(snapshot("a.py"));
    fireEvent.click(await screen.findByRole("option", { name: /a.py/ }));
    fireEvent.click(screen.getByRole("button", { name: "Exportar subgrafo" }));
    const call = request.mock.lastCall!;
    expect(call[1]).toBe("graph.subgraph");
    expect(downloads.downloadJson).not.toHaveBeenCalled();
    act(() => { for (const listener of listeners) listener({ type: "graph.subgraph.result", conversation_id: call[0], id: call[3], subgraph: {
      available: true, ready: true, root: "a.py", truncated: true,
      nodes: [...snapshot("a.py").nodes, ...snapshot("neighbor.py").nodes],
      edges: [{ src: "a.py", dst: "neighbor.py", kind: "imports" }],
    } }); });
    await waitFor(() => expect(downloads.downloadJson).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ root: "a.py", truncated: true, nodes: expect.arrayContaining([expect.objectContaining({ id: "neighbor.py" })]) })));
    expect(await screen.findByText("Subgrafo exportado (acotado a 2 nodos)")).toBeTruthy();
  });
  it("no descarga una respuesta de exportacion de un proyecto abandonado", async () => {
    render(<RuntimeGraphScreen />);
    emit(snapshot("a.py"));
    fireEvent.click(await screen.findByRole("option", { name: /a.py/ }));
    fireEvent.click(screen.getByRole("button", { name: "Exportar subgrafo" }));
    const old = request.mock.lastCall!;
    act(() => {
      useNexoStore.setState({ activeConversationId: "b" });
      for (const listener of listeners) listener({ type: "graph.subgraph.result", conversation_id: old[0], id: old[3], subgraph: { ...snapshot("a.py"), root: "a.py", truncated: false } });
    });
    await act(async () => { await Promise.resolve(); });
    expect(downloads.downloadJson).not.toHaveBeenCalled();
    expect(screen.queryByText(/Subgrafo exportado/)).toBeNull();
  });
  it("muestra las lineas y el techo declarado recibidos del runtime", async () => {
    render(<RuntimeGraphScreen />);
    const data = snapshot("a.py");
    emit({ ...data, nodes: data.nodes.map((node) => ({ ...node, loc: 2, locCeiling: 17, locCeilingSource: "scripts/check_architecture.py:LOC_CEILINGS" })) });
    const option = await screen.findByRole("option", { name: /a.py/ });
    fireEvent.click(option);
    expect(screen.getByRole("progressbar", { name: /techo/i }).getAttribute("aria-valuenow")).toBe("12");
    expect(screen.getByText(/scripts\/check_architecture.py:LOC_CEILINGS/)).toBeTruthy();
  });
  it("carga snapshot real por id y reconstruye desde el control visible", async () => {
    render(<RuntimeGraphScreen />);
    expect(request.mock.lastCall?.[1]).toBe("graph.get");
    emit(snapshot("a.py"));
    expect((await screen.findAllByText("a.py")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: /reconstruir/i }));
    expect(request.mock.lastCall?.[1]).toBe("graph.rebuild");
    emit(snapshot("new.py"));
    expect((await screen.findAllByText("new.py")).length).toBeGreaterThan(0);
  });
  it("descarta respuesta vieja al cambiar de conversacion", async () => {
    render(<RuntimeGraphScreen />);
    const old = request.mock.lastCall!;
    act(() => useNexoStore.setState({ activeConversationId: "b" }));
    expect(request.mock.lastCall?.[0]).toBe("b");
    emit(snapshot("old.py"), old);
    expect(screen.queryByText("old.py")).toBeNull();
    emit(snapshot("current.py"));
    expect((await screen.findAllByText("current.py")).length).toBeGreaterThan(0);
  });
  it("no consulta metodos nuevos cuando el handshake no anuncia la feature", async () => {
    useNexoStore.setState({ capabilities: { features: {} } });
    render(<RuntimeGraphScreen />);
    await waitFor(() => expect(request).not.toHaveBeenCalled());
    expect(screen.getByText(/no disponible todav/i)).toBeTruthy();
  });
});
