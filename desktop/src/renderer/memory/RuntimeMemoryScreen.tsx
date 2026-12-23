import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { MemoryActions } from "./MemoryActions";
import { MemoryScreen } from "./MemoryScreen";
import { requestMemory, toMemorySnapshot } from "./memoryRuntime";
import type { MemorySnapshot } from "./types";

/** Composición de producción: pide `memory.get` para la conversación activa si el motor lo anuncia. */
export function RuntimeMemoryScreen() {
  const { t } = useTranslation("memory");
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const actions = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.memory_actions === 1);
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.memory_view === 1);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const owner = JSON.stringify([id, root]);
  const enabled = ready && supported && !!id;
  const [received, setReceived] = useState<{ owner: string; snapshot: MemorySnapshot } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);

  const load = useCallback((): void => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    setError(null);
    if (!enabled || !id) { setLoading(false); return; }
    setLoading(true);
    void requestMemory(id, controller.signal)
      .then((view) => { if (!controller.signal.aborted) setReceived({ owner, snapshot: toMemorySnapshot(view) }); })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        const message = failure instanceof Error ? failure.message : String(failure);
        setError(t(`failure.${message}`, { defaultValue: message }));
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [enabled, id, owner, t]);

  useEffect(() => { load(); return () => current.current?.abort(); }, [load]);

  const snapshot = enabled && received?.owner === owner ? received.snapshot : undefined;
  return <MemoryScreen snapshot={snapshot} loading={loading} error={error} onRefresh={enabled ? load : undefined}
    actions={enabled && actions && id ? <MemoryActions key={owner} conversationId={id} onChanged={load} /> : null} />;
}
