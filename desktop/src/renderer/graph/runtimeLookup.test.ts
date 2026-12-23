import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { createRuntimeLookup } from "./runtimeLookup";

const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
  model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
});
const listeners = new Set<(event: BridgeEvent) => void>();
let sent = vi.fn();
const apply = (event: BridgeEvent) => { useNexoStore.getState().applyEvent(event); for (const listener of listeners) listener(event); };
const status = (value: "running" | "idle") => apply({ type: "runtime.status", conversation_id: "a", status: value, operation_id: "tool:x" });
const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
const result = (name: string, result: Record<string, unknown>, id = [...sent.mock.calls].reverse().find((call) => call[1] === name)?.[6]): BridgeEvent => ({ type: "tool.result", conversation_id: "a", name, result, id });

function install(runTool = vi.fn()) {
  sent = runTool;
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { runTool, onEvent: (listener) => { listeners.add(listener); return () => listeners.delete(listener); }, onSidecarState: () => () => undefined };
  return runTool;
}

beforeEach(() => {
  listeners.clear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {} });
  apply({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
});
afterEach(() => {
  delete (window as unknown as { nexo?: unknown }).nexo;
  vi.useRealTimers();
});

describe("createRuntimeLookup", () => {
  it("informa el motivo por el que no se puede consultar", () => {
    const port = createRuntimeLookup();
    expect(port.unavailable()).toBe("no-bridge");
    install();
    expect(port.unavailable()).toBeNull();
    useNexoStore.setState({ sidecarState: "down" });
    expect(port.unavailable()).toBe("sidecar");
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null });
    expect(port.unavailable()).toBe("no-conversation");
  });

  it("lanza las herramientas EN SERIE (el bridge solo admite una operacion) y correlaciona los resultados", async () => {
    const runTool = install();
    const promise = createRuntimeLookup().lookup("nexo/validator.py");
    await flush();
    expect(runTool).toHaveBeenCalledTimes(1);
    expect(runTool).toHaveBeenCalledWith("a", "expand_dependencies", { path: "nexo/validator.py" }, undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
    status("running");
    // Un resultado de OTRO archivo no se mezcla.
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "otro.py", dependencies: ["x"] } }, "foreign-request"));
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "nexo\\validator.py", dependencies: ["nexo/contracts.py", "nexo/redaction.py"] } }));
    await flush();
    // Hasta que la sesion libera la operacion no se lanza la segunda: si no, responderia busy.
    expect(runTool).toHaveBeenCalledTimes(1);
    status("idle");
    await flush();
    expect(runTool).toHaveBeenCalledTimes(2);
    expect(runTool).toHaveBeenLastCalledWith("a", "read_related_tests", { path: "nexo/validator.py" }, undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
    apply(result("read_related_tests", { status: "ok", artifacts: { paths: ["tests/test_validator.py"] } }));
    await expect(promise).resolves.toEqual({ path: "nexo/validator.py", dependencies: ["nexo/contracts.py", "nexo/redaction.py"], tests: ["tests/test_validator.py"] });
  });

  it("ignora resultados anteriores a la consulta", async () => {
    install();
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "a.py", dependencies: ["viejo"] } }));
    apply(result("read_related_tests", { status: "ok", artifacts: { paths: ["viejo"] } }));
    const promise = createRuntimeLookup().lookup("a.py");
    await flush();
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "a.py", dependencies: [] } }));
    await flush();
    apply(result("read_related_tests", { status: "ok", artifacts: { paths: [] } }));
    await expect(promise).resolves.toMatchObject({ dependencies: [], tests: [] });
  });

  it("encadena consultas: los tests de la segunda no se atribuyen a la primera", async () => {
    const runTool = install();
    const port = createRuntimeLookup();
    const first = port.lookup("a.py");
    const second = port.lookup("b.py");
    await flush();
    expect(runTool).toHaveBeenCalledTimes(1);
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "a.py", dependencies: ["da"] } }));
    await flush();
    apply(result("read_related_tests", { status: "ok", artifacts: { paths: ["tests/test_a.py"] } }));
    await expect(first).resolves.toMatchObject({ path: "a.py", tests: ["tests/test_a.py"] });
    await flush();
    expect(runTool).toHaveBeenLastCalledWith("a", "expand_dependencies", { path: "b.py" }, undefined, undefined, undefined, expect.stringMatching(/^desktop-tool-/));
    apply(result("expand_dependencies", { status: "ok", artifacts: { path: "b.py", dependencies: [] } }));
    await flush();
    apply(result("read_related_tests", { status: "ok", artifacts: { paths: ["tests/test_b.py"] } }));
    await expect(second).resolves.toMatchObject({ path: "b.py", tests: ["tests/test_b.py"] });
  });

  it("no lanza nada si la conversacion esta ocupada", async () => {
    const runTool = install();
    status("running");
    await expect(createRuntimeLookup().lookup("a.py")).rejects.toThrow("busy");
    expect(runTool).not.toHaveBeenCalled();
  });

  it("rechaza con el motivo del runtime si una herramienta falla", async () => {
    install();
    const promise = createRuntimeLookup().lookup("a.py");
    await flush();
    apply(result("expand_dependencies", { status: "error", output: "Inventario no disponible", artifacts: { path: "a.py" } }));
    await expect(promise).rejects.toThrow("Inventario no disponible");
  });

  it("agota el tiempo si el runtime no responde", async () => {
    vi.useFakeTimers();
    install();
    const promise = createRuntimeLookup({ timeoutMs: 1000 }).lookup("a.py");
    const assertion = expect(promise).rejects.toThrow("timeout");
    await vi.advanceTimersByTimeAsync(1100);
    await assertion;
  });

  it("rechaza sin puente, sin conversacion o con ruta vacia", async () => {
    const port = createRuntimeLookup();
    await expect(port.lookup("a.py")).rejects.toThrow("unavailable");
    install();
    await expect(port.lookup("   ")).rejects.toThrow("empty-path");
  });
});
