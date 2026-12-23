// Raiz de la app. Conecta el stream del puente (onEvent -> applyEvent) y el
// lifecycle del sidecar (onSidecarState) y monta el armazon v1 (shell/AppShell),
// que aplica la apariencia y compone el layout. La suscripcion se limpia al
// desmontar (compatible con StrictMode).
import { useEffect, useRef } from "react";
import "./i18n";
import { getBridge } from "./bridge";
import { useNexoStore } from "./store";
import { applyMissionEvent } from "./mission/missionModel";
import { AppShell } from "./shell/AppShell";
import { MotionProvider } from "./design/motion";
import { ApprovalModal } from "./components/ApprovalModal";
import { ScopeChangeDialog } from "./components/ScopeChangeDialog";
import { Toasts } from "./components/Toasts";
import { PermissionModal } from "./components/PermissionModal";

export default function App() {
  const applyEvent = useNexoStore((s) => s.applyEvent);
  const setSidecarState = useNexoStore((s) => s.setSidecarState);
  const setWorkspace = useNexoStore((s) => s.setWorkspace);
  const hydrateCatalog = useNexoStore((s) => s.hydrateCatalog);
  const hydrated = useRef(false);

  // Suscripcion al puente. Fuente unica del stream de eventos.
  useEffect(() => {
    const bridge = getBridge();
    if (!bridge) {
      useNexoStore
        .getState()
        .pushToast(
          "error",
          "window.nexo no disponible: arranca la app con npm run dev (Electron).",
        );
      return;
    }
    const offEvent = bridge.onEvent((event) => {
      applyEvent(event);
      applyMissionEvent(event);
      const activeId = event.type === "conversation.catalog" ? event.active_conversation_id : event.type === "conversation.changed" && event.change === "active" ? event.conversation.conversation_id : null;
      if (activeId) {
        bridge.requestConversation(activeId);
        bridge.requestStatus(activeId);
        bridge.listModels(activeId);
        bridge.listCommands(activeId);
        bridge.listCredentials(activeId);
        // Recupera la ultima mision (viva o de disco) solo si el motor publica su proyeccion.
        if ((useNexoStore.getState().capabilities?.features as Record<string, unknown> | undefined)?.missions_view === 1) bridge.requestMission?.(activeId);
      }
    });
    const offState = bridge.onSidecarState((state, reason) => {
      setSidecarState(state, reason);
      if (state === "ready" && !hydrated.current) {
        hydrated.current = true;
        hydrateCatalog();
      } else if (state !== "ready") {
        hydrated.current = false;
      }
    });
    let active = true;
    void bridge.getWorkspace().then((workspace) => { if (active) setWorkspace(workspace); }).catch(() => { if (active) setWorkspace(null); });
    return () => {
      active = false;
      offEvent();
      offState();
    };
  }, [applyEvent, setSidecarState, setWorkspace, hydrateCatalog]);

  return (
    <MotionProvider>
      <AppShell />
      <ApprovalModal />
      <PermissionModal />
      <ScopeChangeDialog />
      <Toasts />
    </MotionProvider>
  );
}
