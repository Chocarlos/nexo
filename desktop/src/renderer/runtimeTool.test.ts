import { afterEach, describe, expect, it, vi } from "vitest";
import type { NexoBridgeApi, SidecarState } from "./bridge";
import type { BridgeEvent } from "../shared/protocol";
import { runRuntimeTool, runRuntimeRequest } from "./runtimeTool";

function install() {
  const events = new Set<(event: BridgeEvent) => void>();
  const states = new Set<(state: SidecarState) => void>();
  const runTool = vi.fn((...args: unknown[]) => String(args[6]));
  const api = {
    runTool,
    onEvent: (listener: (event: BridgeEvent) => void) => { events.add(listener); return () => events.delete(listener); },
    onSidecarState: (listener: (state: SidecarState) => void) => { states.add(listener); return () => states.delete(listener); },
  } as unknown as NexoBridgeApi;
  (window as unknown as { nexo: NexoBridgeApi }).nexo = api;
  return { runTool, events, states, emit: (event: BridgeEvent) => { for (const listener of events) listener(event); } };
}

afterEach(() => { delete (window as unknown as { nexo?: unknown }).nexo; vi.useRealTimers(); });

describe("runRuntimeTool", () => {
  it("rechaza sin puente o con cancelacion previa sin enviar", async () => {
    await expect(runRuntimeTool("c", "read_file")).rejects.toThrow("unavailable");
    const port = install();
    const controller = new AbortController(); controller.abort();
    await expect(runRuntimeTool("c", "read_file", {}, { signal: controller.signal })).rejects.toThrow("cancelled");
    expect(port.runTool).not.toHaveBeenCalled();
  });

  it("un fallo sincrono de envio libera todos los listeners", async () => {
    const port = install();
    port.runTool.mockImplementation(() => { throw new Error("send failed"); });
    await expect(runRuntimeTool("c", "write_file")).rejects.toThrow("send failed");
    expect(port.events.size).toBe(0); expect(port.states.size).toBe(0);
  });
  it("consume error global solo cuando el id pertenece a la peticion", async () => {
    const port = install();
    const promise = runRuntimeTool("c", "read_file", {}, { requestId: "own" });
    const assertion = expect(promise).rejects.toThrow("invalid request");
    port.emit({ type: "error", id: "foreign", message: "another request" });
    expect(port.events.size).toBe(1);
    port.emit({ type: "error", id: "own", message: "invalid request" });
    await assertion;
    expect(port.events.size).toBe(0);
  });
  it("correlaciona mismo nombre, respuestas fuera de orden y conversacion", async () => {
    const port = install();
    const a = runRuntimeTool("c", "read_file", { path: "a" }, { requestId: "first" });
    const b = runRuntimeTool("c", "read_file", { path: "b" }, { requestId: "second" });
    const firstDone = vi.fn(); void a.then(firstDone);
    port.emit({ type: "tool.result", id: "first", conversation_id: "other", name: "read_file", result: { output: "wrong" } });
    port.emit({ type: "tool.result", id: "second", conversation_id: "c", name: "read_file", result: { output: "b" } });
    await expect(b).resolves.toEqual({ output: "b" });
    expect(firstDone).not.toHaveBeenCalled();
    port.emit({ type: "tool.result", id: "first", conversation_id: "c", name: "read_file", result: { output: "a" } });
    await expect(a).resolves.toEqual({ output: "a" });
    expect(port.events.size).toBe(0); expect(port.states.size).toBe(0);
  });

  it.each(["busy", "error"] as const)("termina ante %s propio sin esperar timeout", async (type) => {
    const port = install();
    const promise = runRuntimeTool("c", "graph", {}, { requestId: "own" });
    const assertion = expect(promise).rejects.toThrow(type === "busy" ? "busy" : "fallo");
    port.emit(type === "busy" ? { type, id: "own", conversation_id: "c" } : { type, id: "own", conversation_id: "c", code: "failed", message: "fallo" });
    await assertion;
    expect(port.events.size).toBe(0);
  });

  it("no termina por ack/error/busy ajenos ni por nombre distinto", async () => {
    const port = install();
    const controller = new AbortController();
    const promise = runRuntimeTool("c", "read_file", {}, { requestId: "own", signal: controller.signal });
    const assertion = expect(promise).rejects.toThrow("cancelled");
    port.emit({ type: "busy", id: "other", conversation_id: "c" });
    port.emit({ type: "tool.result", id: "own", conversation_id: "c", name: "search_files", result: {} });
    expect(port.events.size).toBe(1);
    controller.abort(); await assertion;
    expect(port.events.size).toBe(0); expect(port.states.size).toBe(0);
  });

  it("limpia listeners en desconexion y timeout sin repetir efectos", async () => {
    vi.useFakeTimers();
    const port = install();
    const disconnected = runRuntimeTool("c", "write_file");
    const assertion = expect(disconnected).rejects.toThrow("disconnected");
    for (const callback of port.states) callback("down");
    await assertion;
    const timeout = runRuntimeTool("c", "write_file", {}, { timeoutMs: 10 });
    const expired = expect(timeout).rejects.toThrow("timeout");
    await vi.advanceTimersByTimeAsync(11); await expired;
    expect(port.runTool).toHaveBeenCalledTimes(2);
    expect(port.events.size).toBe(0); expect(port.states.size).toBe(0);
  });
});

it("espera la liberacion del worker antes de redimir una aprobacion y no acepta otro propietario", async () => {
  const port=install(); const done=vi.fn();
  const promise=runRuntimeRequest("c",id=>{port.runTool("c","add_working_directory",{},undefined,undefined,undefined,id);},event=>event.type==="tool.result"?event.result:undefined,{requestId:"own",waitForApprovalRelease:true});
  void promise.then(done);
  port.emit({type:"tool.result",id:"own",conversation_id:"c",turn_id:"tool:ours",name:"add_working_directory",result:{requires_approval:true,approval_id:"grant"}});
  port.emit({type:"runtime.status",conversation_id:"other",operation_id:"tool:ours",status:"awaiting_approval"});
  port.emit({type:"runtime.status",conversation_id:"c",operation_id:"tool:foreign",status:"awaiting_approval"});
  port.emit({type:"runtime.status",conversation_id:"c",operation_id:"tool:ours",status:"queued"});
  port.emit({type:"runtime.status",conversation_id:"c",operation_id:"tool:ours",status:"running"});
  await Promise.resolve(); expect(done).not.toHaveBeenCalled();
  port.emit({type:"runtime.status",conversation_id:"c",operation_id:"tool:ours",status:"awaiting_approval"});
  await expect(promise).resolves.toEqual({requires_approval:true,approval_id:"grant"}); expect(port.events.size).toBe(0);
});

it.each(["idle", "failed", "interrupted"] as const)("no entrega un grant si la espera termina en %s", async (status) => {
  const port = install();
  const promise = runRuntimeRequest("c", id => {
    port.runTool("c", "add_working_directory", {}, undefined, undefined, undefined, id);
  }, event => event.type === "tool.result" ? event.result : undefined,
  { requestId: "own", waitForApprovalRelease: true });
  const assertion = expect(promise).rejects.toThrow("approval-interrupted");
  port.emit({ type: "tool.result", id: "own", conversation_id: "c", turn_id: "tool:ours",
    name: "add_working_directory", result: { requires_approval: true, approval_id: "grant" } });
  port.emit({ type: "runtime.status", conversation_id: "c", operation_id: "tool:ours", status });
  await assertion;
  expect(port.runTool).toHaveBeenCalledTimes(1);
  expect(port.events.size).toBe(0);
  expect(port.states.size).toBe(0);
});
