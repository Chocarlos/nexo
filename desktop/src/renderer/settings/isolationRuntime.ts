import { isIsolationView, type IsolationView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

export async function requestIsolation(conversationId: string, kind: "isolation.get" | "isolation.set", args: Record<string, unknown>, signal: AbortSignal): Promise<IsolationView> {
  const bridge = getBridge();
  if (!bridge?.requestIsolation) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestIsolation!(conversationId, kind, args, id); },
    (event) => event.type === "isolation.changed" ? { ...event.isolation } : undefined,
    // El sondeo del tier con WSL2 fria puede tardar ~25 s: margen sobre el defecto de 15 s (NEXO-bt4).
    { signal, requestId: `desktop-isolation-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isIsolationView(result) || Boolean(result.confirmation) !== (args.prepare === true)) throw new Error("invalid-isolation");
  return result;
}
