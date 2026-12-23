// Barra de titulo propia (44 px). Es zona de arrastre de la ventana; los controles
// interactivos se excluyen con -webkit-app-region:no-drag (shell.css). En Windows y
// Linux los botones minimizar/maximizar/cerrar los pinta el SO (titleBarOverlay) con
// nuestros colores; aqui solo se reserva su hueco. En el preview de navegador se
// dibujan unos controles decorativos para comparar con los boards.
import { useId, useState } from "react";
import { Button, Menu, MenuItem, MenuTrigger, Popover, Separator, Keyboard, Text } from "react-aria-components";
import { useTranslation } from "react-i18next";
import { getBridge } from "../bridge";
import { useNexoStore } from "../store";
import { selectCanGoBack, selectCanGoForward, selectPanelShown, selectSidebarShown, useUiStore, type PanelTab } from "../uiStore";
import { ActivityDots, Ic, NexoLogo } from "./Ic";
import { basename, selectActiveModel } from "./selectors";
import { RenameDialog } from "./Sidebar";
import type { IconName } from "../ui/iconPaths";

const PANEL_TABS: Array<{ id: PanelTab; icon: IconName }> = [
  { id: "changes", icon: "diff" },
  { id: "terminal", icon: "terminal" },
  { id: "files", icon: "file" },
  { id: "plan", icon: "plan" },
  { id: "layers", icon: "layers" },
];

/** Por debajo de este ancho las pestañas del panel se pliegan en un menu (cabe titulo + campana + controles del SO). */
export const TABS_COLLAPSE_BELOW = 760;

export function TitleBar() {
  const { t } = useTranslation("shell");
  const logoId = useId();
  const route = useUiStore((s) => s.route);
  const canBack = useUiStore(selectCanGoBack);
  const canForward = useUiStore(selectCanGoForward);
  const back = useUiStore((s) => s.back);
  const forward = useUiStore((s) => s.forward);
  const toggleSidebar = useUiStore((s) => s.toggleSidebar);
  const sidebarVisible = useUiStore(selectSidebarShown);
  const panelOpen = useUiStore(selectPanelShown);
  const collapseTabs = useUiStore((s) => s.viewport < TABS_COLLAPSE_BELOW);
  const [renaming, setRenaming] = useState(false);
  const panelTab = useUiStore((s) => s.panelTab);
  const setPanelTab = useUiStore((s) => s.setPanelTab);
  const togglePanel = useUiStore((s) => s.togglePanel);
  const navigate = useUiStore((s) => s.navigate);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const active = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId] : undefined));
  const workspace = useNexoStore((s) => s.workspace);
  const createConversation = useNexoStore((s) => s.createConversation);
  const openAsProject = useNexoStore((s) => s.openAsProject);
  const addWorkingDirectory = useNexoStore((s) => s.addWorkingDirectory);
  const archiveConversation = useNexoStore((s) => s.archiveConversation);
  const inConversation = route === "conversation" && activeId !== null && active !== undefined;
  const title = active?.summary.title ?? "";
  const project = active?.summary.project_id?.trim() || null;
  const folder = (active?.summary.primary_working_directory ?? workspace) || null;

  return (
    <header className="tb" data-platform={getBridge()?.platform ?? "browser"}>
      <span className="tb-brand">
        <NexoLogo id={logoId} />
        {!inConversation ? <span className="tb-name">{t("app")}</span> : null}
      </span>
      <MenuTrigger>
        <Button className="ib" aria-label={t("titlebar.menu")}><Ic name="menu" /></Button>
        <Popover className="pop" placement="bottom start" offset={6}>
          <Menu className="menu" aria-label={t("titlebar.menu")} onAction={(key) => {
            if (key === "new") { createConversation(); navigate("conversation"); }
            else if (key === "project") void openAsProject();
            else if (key === "folder") void addWorkingDirectory();
            else if (key === "settings") navigate("settings");
            else if (key === "diagnostics") navigate("diagnostics");
          }}>
            <AppMenuItem id="new" icon="plus" label={t("sidebar.new")} shortcut="Ctrl N" />
            <AppMenuItem id="project" icon="folder" label={t("menu.openProject")} description={t("menu.openProjectHint")} />
            <AppMenuItem id="folder" icon="folderOpen" label={t("menu.addFolder")} description={t("menu.addFolderHint")} />
            <Separator className="msep" />
            <AppMenuItem id="settings" icon="sliders" label={t("rail.settings")} shortcut="Ctrl ," />
            <AppMenuItem id="diagnostics" icon="shieldOk" label={t("rail.diagnostics")} />
          </Menu>
        </Popover>
      </MenuTrigger>
      {route === "home" || route === "conversation" ? (
        <button type="button" className={`ib${sidebarVisible ? "" : " off"}`} aria-label={t(sidebarVisible ? "titlebar.hideSidebar" : "titlebar.showSidebar")} aria-pressed={sidebarVisible} title={`${t(sidebarVisible ? "titlebar.hideSidebar" : "titlebar.showSidebar")} (Ctrl B)`} onClick={toggleSidebar}><Ic name="sidebar" /></button>
      ) : null}
      {!inConversation ? (
        <>
          <button type="button" className="ib" aria-label={t("titlebar.back")} disabled={!canBack} onClick={back}><Ic name="chevL" /></button>
          <button type="button" className="ib" aria-label={t("titlebar.forward")} disabled={!canForward} onClick={forward}><Ic name="chevR" /></button>
        </>
      ) : (
        <>
          <span className="tb-sep" aria-hidden="true" />
          <MenuTrigger>
            <Button className="chip flat ttlc tb-title" aria-label={t("titlebar.conversationMenu", { title })}>
              <span className="t">{title}</span><Ic name="chevD" size="s" />
            </Button>
            <Popover className="pop" placement="bottom start" offset={6}>
              <Menu className="menu" aria-label={t("titlebar.conversationOptions")} onAction={(key) => {
                if (key === "rename") setRenaming(true);
                else if (key === "archive" && activeId) archiveConversation(activeId);
                else if (key === "folder") void openAsProject();
              }}>
                <AppMenuItem id="rename" icon="pencil" label={t("sidebar.rename")} description={t("sidebar.renameDescription")} />
                <AppMenuItem id="archive" icon="archive" label={t("sidebar.archive")} description={t("sidebar.archiveDescription")} />
                {workspace ? <AppMenuItem id="folder" icon="folderOpen" label={t("menu.openProject")} description={t("menu.openProjectHint")} /> : null}
              </Menu>
            </Popover>
          </MenuTrigger>
          {project ? <span className="chip hide-md tb-static" title={t("titlebar.project")}><Ic name="folder" size="s" /><span className="t">{project}</span></span> : null}
          {folder ? (
            <span className="chip ttlc tb-static tb-folder" title={t("titlebar.worktree", { path: folder })}>
              <Ic name="branch" size="s" /><span className="mono t">{basename(folder)}</span>
            </span>
          ) : null}
        </>
      )}
      <span className="tb-drag" />
      {inConversation && collapseTabs ? (
        <PanelTabsMenu />
      ) : null}
      {inConversation && !collapseTabs ? (
        <div className="tb-tabs" role="group" aria-label={t("panel.label")}>
          {PANEL_TABS.map((tab) => {
            const on = panelOpen && panelTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                className={`tabb${on ? " on" : ""}`}
                aria-pressed={on}
                aria-label={t(`panel.${tab.id}`)}
                title={t(`panel.${tab.id}Tip`)}
                onClick={() => on ? togglePanel(false) : setPanelTab(tab.id)}
              >
                <Ic name={tab.icon} /><span className="lab">{t(`panel.${tab.id}`)}</span>
              </button>
            );
          })}
        </div>
      ) : null}
      <EngineChip compact={inConversation} />
      <button type="button" className="ib" aria-label={t("palette.open")} title={`${t("palette.openTip")} (Ctrl K)`} aria-keyshortcuts="Control+K Meta+K" onClick={() => useUiStore.getState().setPaletteOpen(true)}><Ic name="search" /></button>
      <button type="button" className="ib" aria-label={t("titlebar.notifications")} onClick={() => navigate("inbox")}><Ic name="bell" /></button>
      <WindowControls />
      {renaming && active ? <RenameDialog key={active.summary.conversation_id} item={active.summary} onClose={() => setRenaming(false)} /> : null}
    </header>
  );
}

/** Pestañas del panel plegadas en un menu (ventanas estrechas). */
function PanelTabsMenu() {
  const { t } = useTranslation("shell");
  const panelOpen = useUiStore(selectPanelShown);
  const panelTab = useUiStore((s) => s.panelTab);
  const setPanelTab = useUiStore((s) => s.setPanelTab);
  const togglePanel = useUiStore((s) => s.togglePanel);
  const current = PANEL_TABS.find((tab) => tab.id === panelTab) ?? PANEL_TABS[0];
  return (
    <MenuTrigger>
      {/* Boton de menu: ya expone aria-haspopup/aria-expanded; aria-pressed chocaria con eso.
          La pestaña abierta se anuncia en el menu como elemento marcado (aria-checked). */}
      <Button className={`ib${panelOpen ? " on" : ""}`} aria-label={t("titlebar.panelMenu")}>
        <Ic name={current.icon} />
      </Button>
      <Popover className="pop" placement="bottom end" offset={6}>
        <Menu className="menu" aria-label={t("panel.label")} selectionMode="single" selectedKeys={panelOpen ? [panelTab] : []} onAction={(key) => {
          const id = String(key) as PanelTab;
          if (panelOpen && panelTab === id) togglePanel(false);
          else setPanelTab(id);
        }}>
          {PANEL_TABS.map((tab) => (
            <MenuItem key={tab.id} id={tab.id} className="mi" textValue={t(`panel.${tab.id}`)}>
              {({ isSelected }) => (
                <>
                  <Ic name={tab.icon} />
                  <Text slot="label">{t(`panel.${tab.id}`)}</Text>
                  <span className="mi-k mi-check">{isSelected ? <Ic name="check" /> : null}</span>
                </>
              )}
            </MenuItem>
          ))}
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

function AppMenuItem({ id, icon, label, description, shortcut }: { id: string; icon: IconName; label: string; description?: string; shortcut?: string }) {
  return (
    <MenuItem id={id} className="mi" textValue={label}>
      <Ic name={icon} />
      <Text slot="label">{label}</Text>
      {shortcut ? <Keyboard className="mi-k kbd">{shortcut}</Keyboard> : null}
      {description ? <Text slot="description" className="mi-d">{description}</Text> : null}
    </MenuItem>
  );
}

function EngineChip({ compact }: { compact: boolean }) {
  const { t } = useTranslation("shell");
  const sidecar = useNexoStore((s) => s.sidecarState);
  const protocolOk = useNexoStore((s) => s.protocolOk);
  const protocol = useNexoStore((s) => s.protocolReported);
  const model = useNexoStore(selectActiveModel);
  const navigate = useUiStore((s) => s.navigate);
  let tone = "var(--ok)";
  let text: string;
  if (sidecar === "ready" && protocolOk === false) { tone = "var(--bad)"; text = t("engine.protocol", { version: protocol ?? "?" }); }
  else if (sidecar === "ready") text = model && model.target_id !== "auto" ? t("engine.ready", { model: model.display_name }) : t("engine.readyNoModel");
  else if (sidecar === "starting") { tone = "var(--tx3)"; text = t("engine.starting"); }
  else if (sidecar === "reconnecting") { tone = "var(--warn)"; text = t("engine.reconnecting"); }
  else { tone = "var(--bad)"; text = t("engine.down"); }
  return (
    <button type="button" className={`chip flat tb-engine${compact ? " hide-md" : ""}`} title={t("engine.tooltip")} onClick={() => navigate("models")}>
      {sidecar === "starting" || sidecar === "reconnecting" ? <ActivityDots size={14} /> : <span className="dot" style={{ background: tone }} />}
      <span className="t">{text}</span>
    </button>
  );
}

function WindowControls() {
  const platform = getBridge()?.platform;
  // Electron (win32/linux): el SO pinta los controles en el hueco reservado por CSS.
  if (platform === "win32" || platform === "linux") return <span className="tb-wco" aria-hidden="true" />;
  if (platform === "darwin" || platform === "other") return null;
  // Navegador (preview/mock): controles decorativos, sin accion.
  return (
    <div className="win" aria-hidden="true">
      <span className="wbtn" aria-hidden="true"><svg className="ic s" viewBox="0 0 24 24"><path d="M5 12h14" /></svg></span>
      <span className="wbtn" aria-hidden="true"><svg className="ic s" viewBox="0 0 24 24"><path d="M6 6h12v12H6z" /></svg></span>
      <span className="wbtn x" aria-hidden="true"><svg className="ic s" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18" /></svg></span>
    </div>
  );
}
