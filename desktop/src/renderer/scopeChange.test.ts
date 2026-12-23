import { afterEach, expect, it, vi } from "vitest";
import type { NexoBridgeApi, SidecarState } from "./bridge";
import type { BridgeEvent } from "../shared/protocol";
import { confirmScopeChange, dismissScopeChange, requestScopeChange, useScopeChange } from "./scopeChange";
function install() {
  const events = new Set<(event: BridgeEvent) => void>();
  const states = new Set<(state: SidecarState) => void>();
  const runTool = vi.fn((...args: unknown[]) => String(args[6]));
  const cancel = vi.fn();
  (window as unknown as { nexo: NexoBridgeApi }).nexo = { runTool, cancel,
    onEvent: (fn: (event: BridgeEvent) => void) => { events.add(fn); return () => events.delete(fn); },
    onSidecarState: (fn: (state: SidecarState) => void) => { states.add(fn); return () => states.delete(fn); },
  } as unknown as NexoBridgeApi;
  const emit = (result: Record<string, unknown>, index = runTool.mock.calls.length - 1, conversationId = "a") => {
    const call = runTool.mock.calls[index];
    for (const fn of events) fn({ type: "tool.result", id: call[6] as string, conversation_id: conversationId, name: call[1] as string, turn_id: "tool:owned", result });
    for (const fn of events) fn({ type: "runtime.status", conversation_id: conversationId, operation_id: "tool:owned", status: "awaiting_approval" });
  };
  return { runTool, cancel, events, states, emit };
}
afterEach(() => { useScopeChange.setState({ change: null }); delete (window as { nexo?: unknown }).nexo; vi.useRealTimers(); });
it("cancelar la confirmacion no solicita autoridad ni cambia la carpeta", () => {
  const port = install(); requestScopeChange("a", "C:/repo", "add_working_directory"); dismissScopeChange();
  expect(port.runTool).not.toHaveBeenCalled(); expect(useScopeChange.getState().change).toBeNull();
});
it.each(["add_working_directory", "open_as_project"] as const)("%s confirma el path exacto, el propietario y el grant una sola vez", async (tool) => {
  const port = install(); requestScopeChange("a", "C:/repo", tool);
  const done = confirmScopeChange(); void confirmScopeChange(); dismissScopeChange(); requestScopeChange("b", "C:/other", tool);
  expect(port.runTool).toHaveBeenCalledTimes(1);
  port.emit({ requires_approval: true, approval_id: "grant" }, 0, "b");
  expect(port.runTool).toHaveBeenCalledTimes(1);
  port.emit({ requires_approval: true, approval_id: "grant" });
  await vi.waitFor(() => expect(port.runTool).toHaveBeenCalledTimes(2));
  expect(port.runTool.mock.calls[1].slice(0,6)).toEqual(["a", tool, { path: "C:/repo" }, "grant", undefined, "tool:owned"]);
  port.emit({ status: "ok" }); await done;
  expect(useScopeChange.getState().change).toBeNull(); expect(port.cancel).not.toHaveBeenCalled(); expect(port.events.size).toBe(0);
});
it("permisos automaticos no inventan un grant", async () => {
  const port=install(); requestScopeChange("a", "C:/repo", "add_working_directory"); const done=confirmScopeChange();
  port.emit({status:"ok"}); await done; expect(port.runTool).toHaveBeenCalledTimes(1); expect(useScopeChange.getState().change).toBeNull();
});
it("rechazo o fallo al consumir el grant libera la espera del servidor y muestra error", async () => {
  const port=install(); requestScopeChange("a", "C:/missing", "add_working_directory"); const done=confirmScopeChange();
  port.emit({requires_approval:true,approval_id:"grant"}); await vi.waitFor(()=>expect(port.runTool).toHaveBeenCalledTimes(2));
  port.emit({status:"blocked",blocked_reason:"expired"}); await done;
  expect(port.cancel).toHaveBeenCalledWith("a","tool:owned"); expect(useScopeChange.getState().change?.phase).toBe("error");
});
it.each(["strict", "missing"])("autoridad %s no permite reenviar ni deja un grant pendiente", async kind => {
  const port=install(); requestScopeChange("a","C:/repo","add_working_directory"); const done=confirmScopeChange();
  port.emit({requires_approval:true,...(kind==="strict"?{approval_id:"grant",confirm_strict:true}:{})}); await done;
  expect(port.runTool).toHaveBeenCalledTimes(1); expect(port.cancel).toHaveBeenCalledWith("a","tool:owned");
});
it("desconexion no anuncia exito ni deja listeners", async () => {
  const port=install(); requestScopeChange("a","C:/repo","add_working_directory"); const done=confirmScopeChange();
  for(const fn of port.states) fn("down"); await done; expect(useScopeChange.getState().change?.phase).toBe("error"); expect(port.events.size).toBe(0);
});
it("timeout del consumo revoca el grant exacto", async () => {
  vi.useFakeTimers(); const port=install(); requestScopeChange("a","C:/repo","add_working_directory"); const done=confirmScopeChange();
  port.emit({requires_approval:true,approval_id:"grant"}); await vi.advanceTimersByTimeAsync(1);
  await vi.advanceTimersByTimeAsync(30_000); await done;
  expect(port.cancel).toHaveBeenCalledWith("a","tool:owned"); expect(port.events.size).toBe(0);
});



it("timeout antes de liberar el worker tambien revoca la aprobacion ya recibida", async () => {
  vi.useFakeTimers(); const port=install(); requestScopeChange("a","C:/repo","add_working_directory"); const done=confirmScopeChange();
  const call=port.runTool.mock.calls[0];
  for(const fn of port.events) fn({type:"tool.result",id:call[6] as string,conversation_id:"a",turn_id:"tool:held",name:"add_working_directory",result:{requires_approval:true,approval_id:"grant"}});
  await vi.advanceTimersByTimeAsync(30_000); await done;
  expect(port.runTool).toHaveBeenCalledTimes(1);expect(port.cancel).toHaveBeenCalledWith("a","tool:held");expect(port.events.size).toBe(0);
});
