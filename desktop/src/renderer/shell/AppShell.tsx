// Armazon de la app: barra de titulo, riel, barra lateral (Inicio/Conversacion) y
// la pantalla de la ruta activa. Tambien aplica la apariencia y los atajos globales.
// Las vistas internas entran y salen con el sistema de design/motion.tsx: la pantalla
// nueva sube al aparecer, la barra lateral se ancla o entra como cajon y el fondo de
// los superpuestos se funde.
import { useEffect, useRef, useState } from "react";
import "./shell.css";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { MotionBox, Presence } from "../design/motion";
import { Dialog } from "../ui";
import {
  PENDING_PROMPT_TTL_MS, selectPanelOverlay, selectPanelShown, selectPanelWidth, selectSidebarOverlay, selectSidebarShown, selectSidebarWidth, useUiStore,
  type PanelTab, type Route,
} from "../uiStore";
import { HomeScreen } from "../screens/HomeScreen";
import { ConversationScreen } from "../screens/ConversationScreen";
import { SettingsScreen } from "../screens/SettingsScreen";
import { InlineApproval } from "../components/InlineApproval";
import { FirstRun, shouldShowFirstRun } from "../screens/FirstRun";
import { SidecarBanner } from "../components/SidecarBanner";
import { lazyScreen } from "./lazyScreen";
import { GlobalPalette } from "./palette/GlobalPalette";
import { Rail } from "./Rail";
import { Sidebar } from "./Sidebar";
import { Splitter } from "./Splitter";
import { TitleBar } from "./TitleBar";
import { useAppearance } from "./useAppearance";
import { useOverlayDismiss } from "./useOverlayDismiss";

export { useOverlayDismiss };

// Fuera del bundle inicial (presupuesto de npm run perf): el grafo es la pantalla mas pesada, Revision
// carga su propio cliente. La paleta mantiene su campo disponible desde el primer Ctrl K;
// la bandeja y Modelos se cargan al navegar y mantienen el presupuesto inicial. Diagnostico (licencia,
// actualizaciones y canal) es una pantalla de consulta ocasional: con sus tarjetas superaba el presupuesto inicial.
// Cuenta y licencia (que ahora lee la licencia del motor) es igual de ocasional y tampoco entra en el bundle inicial.
const RuntimeAccountScreen = lazyScreen<object>(() => import("../screens/RuntimeAccountScreen").then((module) => ({ default: module.RuntimeAccountScreen })));
const RuntimeDiagnosticsScreen = lazyScreen<object>(() => import("../screens/RuntimeDiagnosticsScreen").then((module) => ({ default: module.RuntimeDiagnosticsScreen })));
const InboxScreen = lazyScreen<Parameters<typeof import("../screens/InboxScreen").InboxScreen>[0]>(() => import("../screens/InboxScreen").then((module) => ({ default: module.InboxScreen })));
const RuntimeLibraryScreen = lazyScreen<object>(() => import("../library/RuntimeLibraryScreen").then((module) => ({ default: module.RuntimeLibraryScreen })));
const ModelsScreen = lazyScreen<{ onOpenFirstRun: () => void }>(() => import("../screens/ModelsScreen").then((module) => ({ default: module.ModelsScreen })));
const RuntimeObservabilityScreen = lazyScreen<object>(() => import("../observability/RuntimeObservabilityScreen").then((module) => ({ default: module.RuntimeObservabilityScreen })));
const RuntimeMemoryScreen = lazyScreen<object>(() => import("../memory/RuntimeMemoryScreen").then((module) => ({ default: module.RuntimeMemoryScreen })));
const RuntimeReviewScreen = lazyScreen<object>(() => import("../review/RuntimeReviewScreen").then((module) => ({ default: module.RuntimeReviewScreen })));
const RuntimeGraphScreen = lazyScreen<object>(() => import("../graph/RuntimeGraphScreen").then((module) => ({ default: module.RuntimeGraphScreen })));

const WITH_SIDEBAR: ReadonlySet<Route> = new Set(["home", "conversation"]);

export function AppShell() {
  const { t } = useTranslation(["shell", "models"]);
  useAppearance();
  usePendingPrompt();
  const route = useUiStore((s) => s.route);
  const sidebarShown = useUiStore(selectSidebarShown);
  const sidebarOverlay = useUiStore(selectSidebarOverlay);
  const panelShown = useUiStore(selectPanelShown);
  const panelOverlay = useUiStore(selectPanelOverlay);
  const closeOverlays = useUiStore((s) => s.closeOverlays);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const showSidebar = sidebarShown && WITH_SIDEBAR.has(route);
  // Anchos elegidos con los separadores (null = el de CSS). Los cajones superpuestos no se redimensionan.
  const sidebarWidth = useUiStore(selectSidebarWidth);
  const panelWidth = useUiStore(selectPanelWidth);
  const columnStyle = {
    ...(sidebarWidth !== null ? { "--side-w": `${sidebarWidth}px` } : {}),
    ...(panelWidth !== null ? { "--pane-w": `${panelWidth}px` } : {}),
  } as React.CSSProperties;
  // Conversacion sin conversacion activa es Inicio: misma pantalla, sin animar el cambio.
  const screenKey: Route = route === "conversation" && !activeId ? "home" : route;
  const panelVisible = panelShown && route === "conversation" && activeId !== null;
  // Superpuestos (ventanas estrechas): fondo, clic fuera y Esc los cierran y el foco vuelve al disparador.
  const overlayOpen = (showSidebar && sidebarOverlay) || (panelVisible && panelOverlay);
  useViewport();
  const navigate = useUiStore((s) => s.navigate);
  const setPref = useUiStore((s) => s.setPref);
  const firstRunDismissed = useUiStore((s) => s.prefs.firstRunDismissed);
  const firstRunPending = useNexoStore((s) => shouldShowFirstRun({ ...s, dismissed: firstRunDismissed }));
  // Una vez abierto, el asistente sigue abierto aunque el flujo cree una conversacion
  // (paso Modelo) y la condicion deje de cumplirse; solo Saltar/Terminar lo cierran.
  const [firstRunOpen, setFirstRunOpen] = useState(false);
  useEffect(() => { if (firstRunPending) setFirstRunOpen(true); }, [firstRunPending]);
  const closeFirstRun = () => { setFirstRunOpen(false); setPref("firstRunDismissed", true); };
  const showFirstRun = firstRunOpen || firstRunPending;
  // Al cerrar, React Aria devuelve el foco al disparador (p. ej. el botón de Modelos). En el
  // arranque no hay disparador: el foco quedaría en <body>, así que pasa al contenido principal.
  const firstRunWasShown = useRef(false);
  useEffect(() => {
    if (showFirstRun) { firstRunWasShown.current = true; return; }
    if (!firstRunWasShown.current) return;
    firstRunWasShown.current = false;
    let inner = 0;
    const outer = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => {
        const active = document.activeElement;
        if (!active || active === document.body) document.getElementById("content")?.focus();
      });
    });
    return () => { cancelAnimationFrame(outer); cancelAnimationFrame(inner); };
  }, [showFirstRun]);
  useGlobalShortcuts(showFirstRun);
  // El dialogo pertenece a la shell: contiene el foco y permite cancelar incluso si
  // cambia la pantalla activa. El campo está disponible desde la primera apertura.
  const paletteOpen = useUiStore((s) => s.paletteOpen);
  const setPaletteOpen = useUiStore((s) => s.setPaletteOpen);
  useOverlayDismiss(overlayOpen && !showFirstRun, closeOverlays);

  return (
    <div className="shell" style={columnStyle} {...(panelWidth !== null ? { "data-pane-w": "" } : {})}>
      {/* inert bloquea puntero y foco del armazón; el diálogo contiene y devuelve el foco. */}
      <div className="shell-frame" {...(showFirstRun ? { inert: "" } : {})} onClickCapture={showFirstRun ? (event) => { event.preventDefault(); event.stopPropagation(); } : undefined}>
        <a className="skip" href="#content">{t("skip")}</a>
        <TitleBar />
        <div className="shell-body">
          <Rail />
          <Presence>
            {overlayOpen ? <MotionBox key="scrim" preset="scrim" className="shell-scrim" data-testid="shell-scrim" aria-hidden="true" onClick={closeOverlays} /> : null}
          </Presence>
          {/* La salida animada es solo para mostrar/ocultar (Ctrl B). Al cambiar a una ruta sin
              barra, la presencia se monta de nuevo: la barra se retira al instante y la pantalla
              nueva entra ya en su sitio, sin quedar desplazada mientras la barra sale. */}
          <Presence key={WITH_SIDEBAR.has(route) ? "with-sidebar" : "without-sidebar"}>
            {showSidebar ? <Sidebar key="sidebar" /> : null}
          </Presence>
          {showSidebar && !sidebarOverlay ? <Splitter kind="sidebar" /> : null}
          <main className="shell-main" id="content" tabIndex={-1}>
            <SidecarBanner />
            {/* Sin salida: la pantalla anterior se va al instante y la nueva entra (sin esperas). */}
            <div key={screenKey} className="shell-screen enter-screen">
              {screenKey === "home" ? <HomeScreen /> : null}
              {screenKey === "conversation" ? <ConversationScreen /> : null}
              {screenKey === "settings" ? <SettingsScreen /> : null}
              {screenKey === "inbox" ? <InboxScreen renderApproval={(item) => <InlineApproval key={item.conversationId} conversationId={item.conversationId} />} /> : null}
              {screenKey === "models" ? <ModelsScreen onOpenFirstRun={() => setFirstRunOpen(true)} /> : null}
              {screenKey === "review" ? <RuntimeReviewScreen /> : null}
              {screenKey === "library" ? <RuntimeLibraryScreen /> : null}
              {screenKey === "memory" ? <RuntimeMemoryScreen /> : null}
              {screenKey === "diagnostics" ? <RuntimeDiagnosticsScreen /> : null}
              {screenKey === "observability" ? <RuntimeObservabilityScreen /> : null}
              {screenKey === "graph" ? <RuntimeGraphScreen /> : null}
              {screenKey === "account" ? <RuntimeAccountScreen /> : null}
            </div>
          </main>
        </div>
      </div>
      {showFirstRun ? (
        <Dialog open onOpenChange={() => {}} title={t("firstRun.region", { ns: "models" })} hideClose dismissable={false} className="shell-firstrun">
          {/* Solo las salidas explícitas del asistente lo descartan; Esc no valida la configuración. */}
          <FirstRun onFinish={closeFirstRun} onSkip={closeFirstRun} onOpenModels={() => { closeFirstRun(); navigate("models"); }} />
        </Dialog>
      ) : null}
      <Dialog open={paletteOpen} onOpenChange={setPaletteOpen} title={t("palette.label")} hideClose className="shell-palette">
        <GlobalPalette />
      </Dialog>
    </div>
  );
}

/** Mantiene el ancho de la ventana en el uiStore (decide si los paneles van superpuestos). */
export function useViewport(): void {
  const setViewport = useUiStore((s) => s.setViewport);
  useEffect(() => {
    const update = () => setViewport(window.innerWidth);
    update();
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [setViewport]);
}

/**
 * Envia el primer mensaje escrito en Inicio cuando el runtime activa la conversacion
 * NUEVA. Nunca lo manda a una conversacion que ya existia al pedirlo (p. ej. la que
 * el usuario abre mientras se crea, o la activa que restaura el catalogo), lo envia
 * una sola vez y lo descarta si la creacion no llega a tiempo.
 */
export function usePendingPrompt(): void {
  const pending = useUiStore((s) => s.pendingPrompt);
  const setPendingPrompt = useUiStore((s) => s.setPendingPrompt);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const conversation = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId] : undefined));
  const sendChat = useNexoStore((s) => s.sendChat);
  useEffect(() => {
    if (!pending) return undefined;
    const left = pending.createdAt + PENDING_PROMPT_TTL_MS - Date.now();
    if (left <= 0) { setPendingPrompt(null); return undefined; }
    const timer = setTimeout(() => { if (useUiStore.getState().pendingPrompt === pending) setPendingPrompt(null); }, left);
    return () => clearTimeout(timer);
  }, [pending, setPendingPrompt]);
  useEffect(() => {
    if (!pending || !activeId || !conversation) return;
    if (pending.knownIds.includes(activeId)) return;
    if (conversation.messages.length > 0 || conversation.sendPending || conversation.turnInFlight) return;
    // Lectura fresca: si otro render ya lo consumio, no se envia dos veces.
    if (useUiStore.getState().pendingPrompt !== pending) return;
    setPendingPrompt(null);
    sendChat(pending.text);
  }, [pending, activeId, conversation, sendChat, setPendingPrompt]);
}

/** Pestanas del panel con atajo (los mismos que anuncian los tooltips de la barra). */
function panelShortcut(event: KeyboardEvent, key: string): PanelTab | null {
  if (event.shiftKey && key === "d") return "changes";
  if (event.shiftKey && key === "l") return "layers";
  if (!event.shiftKey && (event.code === "Backquote" || key === "`")) return "terminal";
  if (!event.shiftKey && key === "p") return "files";
  return null;
}

export function useGlobalShortcuts(blocked = false): void {
  const toggleSidebar = useUiStore((s) => s.toggleSidebar);
  const navigate = useUiStore((s) => s.navigate);
  const setPanelTab = useUiStore((s) => s.setPanelTab);
  const setPaletteOpen = useUiStore((s) => s.setPaletteOpen);
  const createConversation = useNexoStore((s) => s.createConversation);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // También bloquea eventos enviados a window, que no tienen un target dentro del modal.
      if (blocked) return;
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      // Sin autorrepeticion (mantener Ctrl N no crea N conversaciones), sin IME a
      // medias, sin pisar a quien ya lo gestiono y nunca detras de un dialogo modal.
      if (event.repeat || event.isComposing || event.defaultPrevented) return;
      if (document.querySelector("[aria-modal='true']")) return;
      if (event.target instanceof Element && event.target.closest("[aria-modal='true'], [role='dialog'], [role='alertdialog']")) return;
      // La tarjeta de aprobacion conserva sus teclas y su foco, tambien si un
      // host envia el evento a window en lugar de al elemento activo.
      if ((event.target instanceof Element && event.target.closest(".cv-appr")) || document.activeElement?.closest(".cv-appr")) return;
      const key = event.key.toLowerCase();
      if (key === "k" && !event.shiftKey) { event.preventDefault(); setPaletteOpen(true); }
      else if (key === "b" && !event.shiftKey && WITH_SIDEBAR.has(useUiStore.getState().route)) { event.preventDefault(); toggleSidebar(); }
      else if (key === "n" && !event.shiftKey) { event.preventDefault(); createConversation(); navigate("conversation"); }
      else if (key === "," && !event.shiftKey) { event.preventDefault(); navigate("settings"); }
      else if (useUiStore.getState().route === "conversation" && useNexoStore.getState().activeConversationId) {
        const tab = panelShortcut(event, key);
        if (tab) { event.preventDefault(); setPanelTab(tab); }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [blocked, toggleSidebar, navigate, setPanelTab, setPaletteOpen, createConversation]);
}
