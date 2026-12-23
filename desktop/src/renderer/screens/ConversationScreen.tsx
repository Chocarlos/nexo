// Conversacion: transcripcion, compositor y panel derecho (Cambios, Terminal, Archivos,
// Plan y Capas). Si la conversacion es una mision autonoma y el runtime ha enviado su
// estado, muestra el resumen arriba y el arbol de ejecucion en la pestana Plan.
import { useTranslation } from "react-i18next";
import { ChatStream } from "../components/ChatStream";
import { Composer } from "../components/Composer";
import { useNexoStore } from "../store";
import { selectPanelOverlay, selectPanelShown, useUiStore } from "../uiStore";
import { MotionBox, Presence } from "../design/motion";
import { Ic } from "../shell/Ic";
import { Splitter } from "../shell/Splitter";
import { getBridge } from "../bridge";
import { useMissionStore } from "../mission/missionModel";
import { ExecutionTree, MissionSummary } from "../mission/MissionView";
import { useSummaryCollapse } from "../mission/summaryCollapse";
import { LayersPanel } from "../layers/LayersPanel";
import { TurnChanges } from "../diff/TurnChanges";
import { RuntimeMissionExtras } from "../mission/extras/RuntimeMissionExtras";
import { useComposerBus } from "../components/composerBus";
import { FileViewer } from "../files/FileViewer";
import { CommandLog } from "../terminal/CommandLog";

export function ConversationScreen() {
  const { t } = useTranslation("conversation");
  const panelOpen = useUiStore(selectPanelShown);
  const panelOverlay = useUiStore(selectPanelOverlay);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const mission = useMissionStore((s) => (activeId ? s.byConversation[activeId] : undefined));
  const collapsed = useSummaryCollapse((s) => (activeId ? s.collapsedById[activeId] === true : false));
  const toggleCollapsed = useSummaryCollapse((s) => s.toggle);
  const title = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.summary.title : undefined));
  const details = useNexoStore((s) => (activeId ? s.conversationsById[activeId]?.latestTurnDetails : undefined));
  return (
    <div className="conv">
      {/* Cambiar de conversacion funde el contenido; el armazon no se mueve. */}
      <section key={activeId ?? "none"} className="conv-main enter-fade" aria-label={t("label")}>
        {/* Encabezado de la pagina: el titulo ya se ve en la barra superior, aqui solo para lectores. */}
        <h1 className="sr">{title?.trim() || t("label")}</h1>
        <div className="conv-scroll">
          {details?.details.mission_mode ? <p className="meta" role="status">{t(`composer.mode.${details.details.mission_mode.toLowerCase()}`)}</p> : null}
          {mission ? <div className="conv-mission"><MissionSummary mission={mission} collapsed={collapsed} onToggleCollapsed={() => { if (activeId) toggleCollapsed(activeId); }}
            onStop={activeId && mission.active && mission.turnId ? () => getBridge()?.cancel(activeId, mission.turnId!) : undefined} /></div> : null}
          <ChatStream emptyMode={mission ? "mission" : "chat"} />
        </div>
        <div className="conv-composer"><Composer /></div>
      </section>
      {panelOpen && !panelOverlay ? <Splitter kind="panel" /> : null}
      <Presence initial={false}>
        {panelOpen ? <SidePanel key="pane" /> : null}
      </Presence>
    </div>
  );
}

function SidePanel() {
  const { t } = useTranslation(["shell", "common", "mission"]);
  const tab = useUiStore((s) => s.panelTab);
  const togglePanel = useUiStore((s) => s.togglePanel);
  const navigate = useUiStore((s) => s.navigate);
  const insertCommand = useComposerBus((s) => s.insert);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const mission = useMissionStore((s) => (activeId ? s.byConversation[activeId] : undefined));
  // Unico diff real hoy: el de la ultima propuesta de patch (evento approval), que se
  // conserva al resolverse con su decision. Nunca se afirma que se aplicara.
  const patch = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.lastPatchProposal ?? null : null));
  const details = useNexoStore((s) => (activeId ? s.conversationsById[activeId]?.latestTurnDetails : undefined));
  const title = tab === "plan" && mission ? t("mission:tree") : t(`panel.${tab}`);
  // Ventana estrecha: cajon desde el borde derecho; ancha: columna anclada.
  const overlay = useUiStore(selectPanelOverlay);
  return (
    <MotionBox as="aside" preset={overlay ? "drawerRight" : "dockRight"} className="pane" aria-label={title}>
      <div className="pane-head">
        <h2 className="h2">{title}</h2>
        <span className="grow" />
        <button type="button" className="ib" aria-label={t("panel.close")} onClick={() => togglePanel(false)}><Ic name="x" /></button>
      </div>
      <div key={tab} className="pane-body enter-fade">
      {tab === "plan" ? (
        <div className="pane-plan">
          {mission ? <ExecutionTree mission={mission} /> : null}
          <div className="pane-extras">
            {activeId ? <RuntimeMissionExtras key={activeId} conversationId={activeId} missionId={mission?.missionId} onInsertCommand={insertCommand} onOpenDiagnostics={() => navigate("diagnostics")} /> : null}
          </div>
        </div>
      ) : tab === "layers" && activeId ? (
        <LayersPanel conversationId={activeId} />
      ) : tab === "changes" && activeId ? (
        <TurnChanges key={activeId} conversationId={activeId} title={title} details={details} proposal={patch} />
      ) : tab === "files" ? (
        <FileViewer />
      ) : (
        <CommandLog />
      )}
      </div>
    </MotionBox>
  );
}
