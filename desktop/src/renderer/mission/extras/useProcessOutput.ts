import { useEffect, useState } from "react";
import type { ProcessOutputEvent } from "../../../shared/protocol";
import { getBridge } from "../../bridge";
import { runRuntimeRequest } from "../../runtimeTool";

export interface ProcessLog { lines: string[]; dropped: number; state: ProcessOutputEvent["state"]; exitCode: number | null }
export type ProcessLogs = Record<string, ProcessLog>;
export type OutputStatus = "unavailable" | "connecting" | "live" | "failed";

/** Each mounted owner gets a fresh subscription. No output survives a scope change. */
export function useProcessOutput(conversationId: string, enabled: boolean) {
  const [epoch, setEpoch] = useState(0);
  const owner = `${conversationId}:${enabled}:${epoch}`;
  const [view, setView] = useState<{ owner: string; logs: ProcessLogs; status: OutputStatus }>({ owner: "", logs: {}, status: "unavailable" });
  useEffect(() => {
    const bridge = getBridge();
    if (!enabled || !bridge?.requestView) {
      setView({ owner, logs: {}, status: "unavailable" });
      return;
    }
    const controller = new AbortController();
    const streamId = `proc-${crypto.randomUUID()}`;
    let sequence = 0;
    setView({ owner, logs: {}, status: "connecting" });
    const off = bridge.onEvent((event) => {
      if (!("conversation_id" in event) || event.conversation_id !== conversationId || controller.signal.aborted) return;
      if (event.type === "conversation.scope") { setEpoch((n) => n + 1); return; }
      if (event.type !== "proc.output" || event.stream_id !== streamId || event.sequence <= sequence) return;
      sequence = event.sequence;
      setView((current) => {
        const logs = current.owner === owner ? current.logs : {};
        if (!logs[event.proc_id] && Object.keys(logs).length >= 24) return current;
        const old = logs[event.proc_id];
        const lines = [...(old?.lines ?? []), ...event.lines];
        let dropped = (old?.dropped ?? 0) + event.dropped;
        let chars = lines.reduce((sum, line) => sum + line.length, 0);
        while (lines.length > 80 || chars > 8000) { chars -= lines.shift()!.length; dropped++; }
        return { owner, status: current.status, logs: { ...logs, [event.proc_id]: { lines, dropped, state: event.state, exitCode: event.exit_code } } };
      });
    });
    void runRuntimeRequest(conversationId,
      (id) => { bridge.requestView!(conversationId, "proc.subscribe", id, { stream_id: streamId }); },
      (event) => event.type === "proc.stream.status" && event.stream_id === streamId ? { active: event.active } : undefined,
      { signal: controller.signal, requestId: `desktop-view-${crypto.randomUUID()}` },
    ).then((reply) => {
      if (!controller.signal.aborted) setView((current) => ({ ...current, status: reply.active === true ? "live" : "failed" }));
    }).catch(() => {
      if (!controller.signal.aborted) {
        setView((current) => ({ ...current, status: "failed" }));
        // Timeout is not proof the backend rejected the subscription.
        try { bridge.requestView!(conversationId, "proc.unsubscribe", `desktop-view-${crypto.randomUUID()}`, { stream_id: streamId }); } catch { /* disconnected */ }
      }
    });
    return () => {
      controller.abort();
      off();
      try { bridge.requestView!(conversationId, "proc.unsubscribe", `desktop-view-${crypto.randomUUID()}`, { stream_id: streamId }); } catch { /* disconnected */ }
    };
  }, [conversationId, enabled, epoch, owner]);
  return view.owner === owner ? view : { logs: {}, status: enabled ? "connecting" as const : "unavailable" as const };
}
