import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isLibraryView, type LibraryView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { useNexoStore } from "../store";
import { LibraryScreen } from "./LibraryScreen";
import { LibraryActions } from "./LibraryActions";

export async function requestLibrary(conversationId: string, change?: { skillId: string; enabled: boolean }, signal?: AbortSignal): Promise<LibraryView> {
  const bridge = getBridge();
  if (!bridge?.requestView) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestView!(conversationId, change ? "library.skill.set" : "library.get", id, change ? { skill_id: change.skillId, enabled: change.enabled } : {}); },
    (event) => event.type === "library.snapshot" ? { library: event.library } : undefined,
    { signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isLibraryView(result.library)) throw new Error("invalid-library");
  return result.library;
}

/** Composición de producción: catálogos reales si el motor anuncia `library_view`. */
export function RuntimeLibraryScreen() {
  const { t } = useTranslation("library");
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready" && state.capabilities !== null);
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.library_view === 1);
  const pluginsSupported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.plugin_management === 1);
  const actionsSupported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.library_actions === 1);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const owner = JSON.stringify([id, root]);
  const enabled = ready && supported && !!id;
  const [received, setReceived] = useState<{ owner: string; view: LibraryView } | null>(null);
  const [loading, setLoading] = useState(false);
  const [toggling, setToggling] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);

  const run = useCallback((change?: { skillId: string; enabled: boolean }): void => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    setError(null);
    if (!enabled || !id) { setLoading(false); return; }
    setLoading(true);
    if (change) setToggling(change.skillId);
    void requestLibrary(id, change, controller.signal)
      .then((view) => { if (!controller.signal.aborted) setReceived({ owner, view }); })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        const message = failure instanceof Error ? failure.message : String(failure);
        setError(t(`failure.${message}`, { defaultValue: message }));
      })
      .finally(() => { if (!controller.signal.aborted) { setLoading(false); setToggling(null); } });
  }, [enabled, id, owner, t]);

  useEffect(() => { run(); return () => current.current?.abort(); }, [run]);

  // Motor sin handshake → no listo; listo sin la vista → el bridge no la ofrece; con la vista pero sin conversación → falta abrir una.
  if (!enabled) return <LibraryScreen unavailable={!ready ? "offline" : !supported ? "unsupported" : "noConversation"} />;
  return (
    <LibraryScreen catalog={{
      view: received?.owner === owner ? received.view : null, loading, error, togglingSkill: toggling,
      onRefresh: () => run(), onToggleSkill: (skillId, value) => run({ skillId, enabled: value }),
      actions: actionsSupported && received?.owner === owner ? <LibraryActions key={owner} pluginsSupported={pluginsSupported} conversationId={id} view={received.view} onChanged={() => run()} /> : undefined,
    }} />
  );
}
