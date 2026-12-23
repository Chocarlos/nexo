import { getBridge } from "./bridge";
import type { BridgeEvent } from "../shared/protocol";

export interface RuntimeToolOptions {
  timeoutMs?: number;
  signal?: AbortSignal;
  requestId?: string;
  /** Wait for the worker to release its approval before a grant replay. */
  waitForApprovalRelease?: boolean;
}

export function runRuntimeTool(conversationId: string, name: string, args: Record<string, unknown> = {}, options: RuntimeToolOptions = {}): Promise<Record<string, unknown>> {
  const bridge = getBridge();
  if (!bridge) return Promise.reject(new Error("unavailable"));
  return runRuntimeRequest(conversationId, (id) => { bridge.runTool(conversationId, name, args, undefined, undefined, undefined, id); },
    (event) => event.type === "tool.result" && event.name === name ? event.result : undefined, options);
}

/** One request, one response. Never infer ownership from a tool name or an ack. */
export function runRuntimeRequest(
  conversationId: string,
  send: (id: string) => void,
  accept: (event: BridgeEvent) => Record<string, unknown> | undefined,
  options: RuntimeToolOptions = {},
): Promise<Record<string, unknown>> {
  const bridge = getBridge();
  if (!bridge) return Promise.reject(new Error("unavailable"));
  if (options.signal?.aborted) return Promise.reject(new Error("cancelled"));
  const requestId = options.requestId ?? `desktop-tool-${globalThis.crypto.randomUUID()}`;
  return new Promise((resolve, reject) => {
    let done = false;
    let approvalResult: Record<string, unknown> | undefined;
    let approvalOperation: string | undefined;
    let offEvent = () => {};
    let offState = () => {};
    const finish = (error?: Error, result?: Record<string, unknown>) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      offEvent(); offState();
      options.signal?.removeEventListener("abort", abort);
      if (error) reject(error); else resolve(result!);
    };
    const abort = () => finish(new Error("cancelled"));
    const timer = setTimeout(() => finish(new Error("timeout")), options.timeoutMs ?? 15_000);
    options.signal?.addEventListener("abort", abort, { once: true });
    const receive = (event: BridgeEvent) => {
      if (approvalResult && event.type === "runtime.status" && event.conversation_id === conversationId && event.operation_id === approvalOperation && !["running", "queued"].includes(event.status)) {
        if (event.status === "awaiting_approval") finish(undefined, approvalResult);
        else finish(new Error("approval-interrupted"));
        return;
      }
      if (!("id" in event) || event.id !== requestId) return;
      if ("conversation_id" in event && event.conversation_id !== undefined && event.conversation_id !== conversationId) return;
      if (event.type !== "error" && (!("conversation_id" in event) || event.conversation_id !== conversationId)) return;
      if (event.type === "busy") finish(new Error("busy"));
      else if (event.type === "error") finish(Object.assign(new Error(event.message), event.code ? { code: event.code } : {}));
      else {
        const reply = accept(event);
        if (reply !== undefined) {
          if (options.waitForApprovalRelease && event.type === "tool.result" && event.result.requires_approval === true && event.turn_id) {
            approvalResult = reply; approvalOperation = event.turn_id;
          } else finish(undefined, reply);
        }
      }
    };
    try {
      offEvent = bridge.onEvent(receive);
      if (done) { offEvent(); return; }
      offState = bridge.onSidecarState((state) => { if (state !== "ready") finish(new Error("disconnected")); });
      if (done) { offState(); return; }
      // Register first: even an immediate response belongs to this request.
      send(requestId);
    } catch (error) {
      finish(error instanceof Error ? error : new Error(String(error)));
    }
  });
}
