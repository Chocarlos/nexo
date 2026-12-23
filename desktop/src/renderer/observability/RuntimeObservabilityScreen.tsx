import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isObservabilityView, type ObservabilityView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { useNexoStore } from "../store";
import { ObservabilityScreen } from "./ObservabilityScreen";

export async function requestObservability(conversationId: string, signal?: AbortSignal): Promise<ObservabilityView> {
  const bridge = getBridge();
  if (!bridge?.requestView) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestView!(conversationId, "observability.get", id); },
    (event) => event.type === "observability.snapshot" ? { observability: event.observability } : undefined,
    { signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isObservabilityView(result.observability)) throw new Error("invalid-observability");
  return result.observability;
}

/** Composición de producción: añade el historial del proyecto si el motor anuncia `observability_view`. */
export function RuntimeObservabilityScreen() {
  const { t } = useTranslation("observability");
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.observability_view === 1);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const owner = JSON.stringify([id, root]);
  const enabled = ready && supported && !!id;
  const [received, setReceived] = useState<{ owner: string; view: ObservabilityView } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);

  const load = useCallback((): void => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    setError(null);
    if (!enabled || !id) { setLoading(false); return; }
    setLoading(true);
    void requestObservability(id, controller.signal)
      .then((view) => { if (!controller.signal.aborted) setReceived({ owner, view }); })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        const message = failure instanceof Error ? failure.message : String(failure);
        setError(t(`failure.${message}`, { defaultValue: message }));
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [enabled, id, owner, t]);

  useEffect(() => { load(); return () => current.current?.abort(); }, [load]);

  if (!enabled) return <ObservabilityScreen />;
  return <ObservabilityScreen history={{ view: received?.owner === owner ? received.view : null, loading, error, onRefresh: load }} />;
}
