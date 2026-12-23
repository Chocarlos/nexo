import { isMemoryView, type MemoryView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import type { MemorySnapshot } from "./types";

/** Una peticion `memory.get` correlada; rechaza respuestas fuera de contrato. */
export async function requestMemory(conversationId: string, signal?: AbortSignal): Promise<MemoryView> {
  const bridge = getBridge();
  if (!bridge?.requestView) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestView!(conversationId, "memory.get", id); },
    (event) => event.type === "memory.snapshot" ? { memory: event.memory } : undefined,
    { signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isMemoryView(result.memory)) throw new Error("invalid-memory");
  return result.memory;
}

/** Proyecta la vista del bridge en el snapshot que pinta MemoryScreen; lo no disponible queda ausente. */
export function toMemorySnapshot(view: MemoryView): MemorySnapshot {
  const { operational, dream, index } = view;
  return {
    ...(operational.available ? { operational: {
      failures: operational.failures.map((item) => ({ title: item.signature, detail: item.fix ? `${item.module} → ${item.fix}` : item.module, confidence: item.confidence, observations: item.observations })),
      repairs: operational.repairs.map((item) => ({ title: item.change, detail: item.module, confidence: item.confidence, observations: item.observations, testsPassed: item.tests_passed })),
      preferences: operational.preferences.map((item) => ({ title: item.key, detail: item.value })),
    } } : {}),
    risk: view.risk.map((item) => ({ module: item.module, score: Math.round(item.score * 100) })),
    ...(dream.available ? { dream: { due: dream.due, lastDreamAt: dream.last_dream_at, secondsUntilDue: dream.seconds_until_due, turnsUntilDue: dream.turns_until_due } } : {}),
    ...(index.available ? { index: { fileCount: index.file_count, chunkCount: index.chunk_count, updatedAt: index.updated_at, semanticSearch: index.semantic_search, truncated: index.truncated } } : {}),
    loaded: true,
  };
}
