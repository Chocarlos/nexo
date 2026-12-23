import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { isTurnModeState, type TurnModeState } from "../../shared/protocol";

export async function requestResponseMode(conversationId: string, kind: "mode.get" | "mode.set", args: Record<string, unknown>, signal: AbortSignal): Promise<TurnModeState> {
  const bridge = getBridge();
  if (!bridge?.requestResponseMode) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestResponseMode!(conversationId, kind, args, id); },
    (event) => event.type === "mode.changed" ? { ...event.mode } : undefined,
    { signal, requestId: `desktop-response-mode-${globalThis.crypto.randomUUID()}` },
  );
  if (!isTurnModeState(result)) throw new Error("invalid-response-mode");
  return { control: result.control, pinned_mode: result.pinned_mode, effective_mode: result.effective_mode };
}
