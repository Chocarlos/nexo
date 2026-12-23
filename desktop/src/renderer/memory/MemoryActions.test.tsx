import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, MemoryActionResult } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { MemoryActions } from "./MemoryActions";

const listeners=new Set<(event: BridgeEvent) => void>();
const requests=vi.fn((_cid: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const changed=vi.fn();
const pattern={ id: "a".repeat(64), kind: "failure" as const, module: "app.py", summary: "TypeError" };
const value=(extra: Partial<MemoryActionResult> = {}): MemoryActionResult => ({ operation: "status", status: "ok", summary: "Memoria", patterns: [pattern], approval_id: null, confirmation_token: null, expires_at: null, ...extra });
function emit(index: number, result: MemoryActionResult) {
  const [cid,,id]=requests.mock.calls[index];
  act(() => listeners.forEach((fn) => fn({ type: "memory.action.result", id, conversation_id: cid, result })));
}
async function start() {
  const view=render(<MemoryActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));emit(0,value());
  await waitFor(() => expect(screen.getByRole("button",{name:"Lanzar Dream"}).hasAttribute("disabled")).toBe(false));return view;
}
beforeEach(() => {
 setLanguage("es");listeners.clear();requests.mockClear();changed.mockClear();
 (globalThis as unknown as {nexo:Partial<NexoBridgeApi>}).nexo={requestView:requests as never,onEvent:(fn)=>{listeners.add(fn);return()=>{listeners.delete(fn);};},onSidecarState:()=>()=>{}};
});
afterEach(()=>{cleanup();delete(globalThis as unknown as {nexo?:unknown}).nexo;});
it("olvida solo el digest confirmado con grant y token",async()=>{
 await start();fireEvent.change(screen.getByRole("combobox"),{target:{value:pattern.id}});fireEvent.click(screen.getByRole("button",{name:"Olvidar patrón"}));
 await waitFor(()=>expect(requests).toHaveBeenCalledTimes(2));
 expect(requests.mock.calls[1][3]).toEqual({operation:"forget",pattern_id:pattern.id});
 emit(1,value({operation:"forget",status:"approval_required",approval_id:"grant",confirmation_token:"forget",expires_at:"2099-01-01"}));
 const confirm=await screen.findByRole("button",{name:"Confirmar"});expect(confirm.hasAttribute("disabled")).toBe(true);
 fireEvent.change(screen.getByRole("textbox",{name:/forget/}),{target:{value:"forget"}});fireEvent.click(confirm);
 await waitFor(()=>expect(requests).toHaveBeenCalledTimes(3));expect(requests.mock.calls[2][3]).toEqual({operation:"forget",pattern_id:pattern.id,approval_id:"grant",confirmation_token:"forget"});
 emit(2,value({operation:"forget",summary:"Patron olvidado",patterns:[]}));await waitFor(()=>expect(changed).toHaveBeenCalledOnce());
 expect(screen.getByRole("button",{name:"Olvidar patrón"}).hasAttribute("disabled")).toBe(true);
});
it("Dream prepara una aprobacion y cancelar no inicia el ciclo",async()=>{
 const view=await start();fireEvent.click(screen.getByRole("button",{name:"Lanzar Dream"}));await waitFor(()=>expect(requests).toHaveBeenCalledTimes(2));
 emit(1,value({operation:"dream",status:"approval_required",approval_id:"grant",confirmation_token:"dream",expires_at:"2099-01-01"}));
 fireEvent.click(await screen.findByRole("button",{name:"Cancelar"}));expect(requests).toHaveBeenCalledTimes(2);expect(changed).not.toHaveBeenCalled();view.unmount();expect(listeners.size).toBe(0);
});
