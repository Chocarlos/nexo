// Barra lateral de conversaciones: listas globales con filtro por estado y por
// proyecto (decision de Carlos), busqueda, grupos por fecha y acciones de fila
// (renombrar, archivar/restaurar, borrar con confirmacion; la palabra a teclear es opcional).
import { useMemo, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Input,
  Label,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
  Text,
  TextField,
} from "react-aria-components";
import { useTranslation } from "react-i18next";
import type { ConversationSummary } from "../../shared/protocol";
import { MotionBox } from "../design/motion";
import { useNexoStore } from "../store";
import { Callout } from "../ui";
import { selectSidebarOverlay, useUiStore, type SidebarFilter } from "../uiStore";
import { ActivityDots, Ic } from "./Ic";
import { dateGroup, isActiveStatus, projectsOf, shortTime, type DateGroup } from "./selectors";
import { phaseProgress, statusTone, useMissionStore, type MissionSnapshot } from "../mission/missionModel";

const GROUP_ORDER: DateGroup[] = ["today", "yesterday", "week", "older"];

export function Sidebar() {
  // Ventana estrecha: cajon que entra desde el borde; ancha: columna anclada.
  const overlay = useUiStore(selectSidebarOverlay);
  const { t, i18n } = useTranslation("shell");
  const order = useNexoStore((s) => s.conversationOrder);
  const byId = useNexoStore((s) => s.conversationsById);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const activate = useNexoStore((s) => s.activateConversation);
  const create = useNexoStore((s) => s.createConversation);
  const search = useNexoStore((s) => s.conversationSearch);
  const setSearch = useNexoStore((s) => s.setConversationSearch);
  const route = useUiStore((s) => s.route);
  const navigate = useUiStore((s) => s.navigate);
  const closeOverlays = useUiStore((s) => s.closeOverlays);
  const filter = useUiStore((s) => s.sidebarFilter);
  const setFilter = useUiStore((s) => s.setSidebarFilter);
  const project = useUiStore((s) => s.projectFilter);
  const setProject = useUiStore((s) => s.setProjectFilter);
  const searchOpen = useUiStore((s) => s.searchOpen);
  const setSearchOpen = useUiStore((s) => s.setSearchOpen);
  const missions = useMissionStore((s) => s.byConversation);
  const hasMissions = Object.keys(missions).length > 0;
  const [renaming, setRenaming] = useState<ConversationSummary | null>(null);
  const [deleting, setDeleting] = useState<ConversationSummary | null>(null);

  const all = useMemo(() => order.map((id) => byId[id]?.summary).filter((item): item is ConversationSummary => item !== undefined), [order, byId]);
  const projects = useMemo(() => projectsOf(all), [all]);
  const query = search.trim().toLocaleLowerCase();
  const visible = all
    .filter((item) => filter !== "active" || isActiveStatus(item.runtime_status))
    .filter((item) => filter !== "missions" || missions[item.conversation_id] !== undefined)
    .filter((item) => !project || item.project_id?.trim() === project)
    .filter((item) => !query || item.title.toLocaleLowerCase().includes(query) || (item.project_id ?? "").toLocaleLowerCase().includes(query));
  const live = visible.filter((item) => item.archived_at === null).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  const archived = visible.filter((item) => item.archived_at !== null);
  const groups = GROUP_ORDER.map((group) => [group, live.filter((item) => dateGroup(item.updated_at) === group)] as const).filter(([, items]) => items.length > 0);

  const open = (item: ConversationSummary) => {
    if (item.archived_at !== null) return;
    navigate("conversation");
    activate(item.conversation_id);
    // En ventanas estrechas la barra va superpuesta: se cierra al elegir, sin tocar la preferencia guardada.
    closeOverlays();
  };

  const row = (item: ConversationSummary) => (
    <ConversationItem
      key={item.conversation_id}
      item={item}
      mission={missions[item.conversation_id]}
      active={route === "conversation" && activeId === item.conversation_id}
      isCurrent={activeId === item.conversation_id}
      meta={shortTime(item.updated_at, i18n.language, t("time.now"))}
      onOpen={() => open(item)}
      onRename={() => setRenaming(item)}
      onDelete={() => setDeleting(item)}
    />
  );

  return (
    <MotionBox as="aside" preset={overlay ? "drawerLeft" : "dockLeft"} className="side" aria-label={t("sidebar.label")}>
      <div className="side-head">
        <h2 className="h2 side-title">{t("sidebar.title")}</h2>
        <button type="button" className="ib" aria-label={t("sidebar.search")} aria-pressed={searchOpen} title={t("sidebar.search")} onClick={() => { setSearchOpen(!searchOpen); if (searchOpen) setSearch(""); }}>
          <Ic name="search" />
        </button>
      </div>
      {searchOpen ? (
        <div className="side-search rise">
          <label className="sr" htmlFor="side-search">{t("sidebar.search")}</label>
          <input id="side-search" className="field" type="search" autoFocus value={search} placeholder={t("sidebar.searchPlaceholder")} onChange={(event) => setSearch(event.currentTarget.value)} onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); setSearch(""); setSearchOpen(false); } }} />
          <p className="sr" role="status">{t("sidebar.results", { count: visible.length })}</p>
        </div>
      ) : null}
      <button type="button" className="row side-new" onClick={() => { create(); navigate("conversation"); }}>
        <Ic name="plus" /><span className="ttl">{t("sidebar.new")}</span><span className="kbd">Ctrl N</span>
      </button>
      <div className="side-filters">
        <div className="seg" role="group" aria-label={t("sidebar.filter")}>
          {(["all", "active", "missions"] as SidebarFilter[]).map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={filter === value}
              disabled={value === "missions" && !hasMissions}
              title={value === "missions" && !hasMissions ? t("sidebar.missionsUnavailable") : undefined}
              onClick={() => setFilter(value)}
            >{t(`sidebar.${value}`)}</button>
          ))}
        </div>
      </div>
      <MenuTrigger>
        <Button className="row side-project" aria-label={t("sidebar.projectFilter")}>
          <Ic name="folder" /><span className="ttl">{project ?? t("sidebar.allProjects")}</span><Ic name="chevD" size="s" />
        </Button>
        <Popover className="pop" placement="bottom start" offset={4}>
          <Menu className="menu" aria-label={t("sidebar.projectFilter")} selectionMode="single" selectedKeys={[project ?? "__all"]} onAction={(key) => setProject(key === "__all" ? null : String(key))}>
            <MenuItem id="__all" className="mi" textValue={t("sidebar.allProjects")}>
              {({ isSelected }) => (<><span className="mi-check">{isSelected ? <Ic name="check" /> : null}</span><Text slot="label">{t("sidebar.allProjects")}</Text></>)}
            </MenuItem>
            {projects.map((name) => (
              <MenuItem key={name} id={name} className="mi" textValue={name}>
                {({ isSelected }) => (<><span className="mi-check">{isSelected ? <Ic name="check" /> : null}</span><Text slot="label">{name}</Text></>)}
              </MenuItem>
            ))}
          </Menu>
        </Popover>
      </MenuTrigger>
      <nav className="side-list" aria-label={t("sidebar.label")}>
        {groups.map(([group, items]) => (
          <section key={group} aria-label={t(`sidebar.groups.${group}`)}>
            <p className="lbl side-group">{t(`sidebar.groups.${group}`)}</p>
            <ul className="side-ul">{items.map(row)}</ul>
          </section>
        ))}
        {archived.length > 0 ? (
          <section aria-label={t("sidebar.groups.archived")}>
            <p className="lbl side-group">{t("sidebar.groups.archived")}</p>
            <ul className="side-ul">{archived.map(row)}</ul>
          </section>
        ) : null}
        {visible.length === 0 ? <p className="meta side-empty">{all.length === 0 ? t("sidebar.empty") : t("sidebar.emptyFiltered")}</p> : null}
      </nav>
      <RenameDialog key={renaming?.conversation_id ?? "none"} item={renaming} onClose={() => setRenaming(null)} />
      <DeleteDialog item={deleting} onClose={() => setDeleting(null)} />
    </MotionBox>
  );
}

function MissionRing({ mission }: { mission: MissionSnapshot }) {
  const { t } = useTranslation("mission");
  const circumference = 50.3;
  const tone = statusTone(mission.status);
  const color = tone === "ok" ? "var(--ok)" : tone === "warn" ? "var(--warn)" : tone === "bad" ? "var(--bad)" : tone === "mut" ? "var(--tx3)" : "var(--acc)";
  return (
    <svg className="ic" viewBox="0 0 24 24" role="img" aria-label={t(`status.${mission.status}`)}>
      <circle cx="12" cy="12" r="8" style={{ stroke: "var(--line2)" }} />
      <circle cx="12" cy="12" r="8" style={{ stroke: color }} strokeDasharray={`${(phaseProgress(mission.phase, mission.status) * circumference).toFixed(1)} ${circumference}`} transform="rotate(-90 12 12)" />
    </svg>
  );
}

function StatusIcon({ item, mission }: { item: ConversationSummary; mission?: MissionSnapshot }) {
  const { t } = useTranslation("shell");
  const status = item.runtime_status;
  if (mission && item.archived_at === null) return <MissionRing mission={mission} />;
  if (item.archived_at !== null) return <Ic name="archive" label={t("sidebar.status.archived")} style={{ color: "var(--tx3)" }} />;
  if (status === "running") return <ActivityDots label={t("sidebar.status.running")} />;
  if (status === "awaiting_approval") return <span className="side-wait" role="img" aria-label={t("sidebar.status.awaiting_approval")}><span className="dot" /></span>;
  if (status === "queued") return <Ic name="refresh" label={item.queued_position ? t("sidebar.status.queuedAt", { position: item.queued_position }) : t("sidebar.status.queued")} style={{ color: "var(--tx3)" }} />;
  if (status === "failed") return <Ic name="alert" label={t("sidebar.status.failed")} style={{ color: "var(--bad)" }} />;
  if (status === "interrupted") return <Ic name="hand" label={t("sidebar.status.interrupted")} style={{ color: "var(--warn)" }} />;
  return <Ic name="chat" style={{ color: "var(--tx3)" }} />;
}

function ConversationItem({ item, mission, active, isCurrent, meta, onOpen, onRename, onDelete }: {
  item: ConversationSummary; mission?: MissionSnapshot; active: boolean; isCurrent: boolean; meta: string;
  onOpen: () => void; onRename: () => void; onDelete: () => void;
}) {
  const { t } = useTranslation("shell");
  const archive = useNexoStore((s) => s.archiveConversation);
  const restore = useNexoStore((s) => s.restoreConversation);
  const archived = item.archived_at !== null;
  const busy = isActiveStatus(item.runtime_status);
  return (
    <li className={`side-item${active ? " on" : ""}${archived ? " archived" : ""}`}>
      <button
        type="button"
        className={`row${active ? " on" : ""}`}
        aria-current={active ? "page" : undefined}
        aria-disabled={archived || undefined}
        title={archived ? t("sidebar.archivedHint") : item.title}
        onClick={onOpen}
      >
        <StatusIcon item={item} mission={mission} />
        <span className="ttl">{item.title}</span>
        <span className="meta nw side-meta">{meta}</span>
      </button>
      <MenuTrigger>
        <Button className="ib xs side-more" aria-label={t("sidebar.actions", { title: item.title })}><Ic name="dots" size="s" style={{ strokeWidth: 2.6 }} /></Button>
        <Popover className="pop" placement="bottom end" offset={4}>
          <Menu
            className="menu"
            aria-label={t("sidebar.actions", { title: item.title })}
            onAction={(key) => {
              if (key === "rename") onRename();
              else if (key === "archive") (archived ? restore : archive)(item.conversation_id);
              else if (key === "delete") onDelete();
            }}
          >
            <MenuItem id="rename" className="mi" textValue={t("sidebar.rename")}>
              <Ic name="pencil" /><Text slot="label">{t("sidebar.rename")}</Text><Text slot="description" className="mi-d">{t("sidebar.renameDescription")}</Text>
            </MenuItem>
            <MenuItem id="archive" className="mi" textValue={archived ? t("sidebar.restore") : t("sidebar.archive")}>
              <Ic name="archive" /><Text slot="label">{archived ? t("sidebar.restore") : t("sidebar.archive")}</Text>
              <Text slot="description" className="mi-d">{archived ? t("sidebar.restoreDescription") : t("sidebar.archiveDescription")}</Text>
            </MenuItem>
            <MenuItem id="delete" className="mi mi-danger" textValue={t("sidebar.delete")}>
              <Ic name="trash" /><Text slot="label">{t("sidebar.delete")}</Text>
              <Text slot="description" className="mi-d">{busy ? t("sidebar.deleteDescriptionWorking") : isCurrent ? t("sidebar.deleteDescriptionOpen") : t("sidebar.deleteDescription")}</Text>
            </MenuItem>
          </Menu>
        </Popover>
      </MenuTrigger>
    </li>
  );
}

/** El puente rechaza titulos de mas de 200 caracteres (ipc.ts MAX_TITLE): el campo no deja escribir mas, en lugar de perder el texto al enviar. */
export const MAX_TITLE_LENGTH = 200;

export function RenameDialog({ item, onClose }: { item: ConversationSummary | null; onClose: () => void }) {
  const { t } = useTranslation(["shell", "common"]);
  const rename = useNexoStore((s) => s.renameConversation);
  const [value, setValue] = useState(item?.title ?? "");
  const submit = () => { if (item && value.trim()) { rename(item.conversation_id, value); onClose(); } };
  return (
    <ModalOverlay className="scrim" isOpen={item !== null} onOpenChange={(open) => { if (!open) onClose(); }} isDismissable>
      <Modal className="dlg">
        <Dialog className="dlg-body">
          <Heading slot="title" className="h2">{t("sidebar.renameTitle")}</Heading>
          <form onSubmit={(event) => { event.preventDefault(); submit(); }} className="dlg-form">
            <TextField value={value} onChange={setValue} autoFocus>
              <Label className="meta">{t("sidebar.renameLabel")}</Label>
              <Input className="field" maxLength={MAX_TITLE_LENGTH} />
            </TextField>
            <div className="dlg-actions">
              <Button className="btn ghost" onPress={onClose}>{t("common:cancel")}</Button>
              <Button className="btn pri" type="submit" isDisabled={!value.trim()}>{t("sidebar.renameConfirm")}</Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function DeleteDialog({ item, onClose }: { item: ConversationSummary | null; onClose: () => void }) {
  const { t } = useTranslation(["shell", "common"]);
  const remove = useNexoStore((s) => s.deleteConversation);
  const isOpen = useNexoStore((s) => item !== null && s.activeConversationId === item.conversation_id);
  const requirePhrase = useUiStore((s) => s.prefs.confirmDeletePhrase);
  const [value, setValue] = useState("");
  const phrase = t("sidebar.deletePhrase");
  const working = item !== null && isActiveStatus(item.runtime_status);
  // Un solo aviso: lo que pasara con la conversacion (se detiene su trabajo, se pasa a otra, o las dos cosas).
  const notice = isOpen && working ? "both" : isOpen ? "open" : working ? "working" : null;
  // La palabra es una comodidad contra pulsaciones sin querer (se puede apagar en Ajustes). Al motor siempre
  // llega la confirmacion exacta `borrar <id>`: la compone aqui el dialogo, la persona no teclea el uuid.
  // Sin campo, el foco inicial cae en Cancelar: Enter nunca borra sin querer.
  const confirmed = !requirePhrase || value.trim().toLocaleLowerCase() === phrase.toLocaleLowerCase();
  const submit = () => { if (item && confirmed && remove(item.conversation_id, `borrar ${item.conversation_id}`)) { setValue(""); onClose(); } };
  return (
    <ModalOverlay className="scrim" isOpen={item !== null} onOpenChange={(open) => { if (!open) { setValue(""); onClose(); } }} isDismissable>
      <Modal className="dlg">
        <Dialog className="dlg-body" role="alertdialog">
          <Heading slot="title" className="h2">{t("sidebar.deleteTitle", { title: item?.title ?? "" })}</Heading>
          <form onSubmit={(event) => { event.preventDefault(); submit(); }} className="dlg-form">
            <p className="dlg-text">{t("sidebar.deleteBody")}</p>
            {notice ? <Callout tone="warn" icon={working ? "alert" : "info"} title={t(`sidebar.deleteNotice.${notice}.title`)}>{t(`sidebar.deleteNotice.${notice}.body`)}</Callout> : null}
            {requirePhrase ? (
              <TextField value={value} onChange={setValue} autoFocus>
                <Label className="dlg-text">{t("sidebar.deletePhrasePrompt")} <span className="inl">{phrase}</span></Label>
                <Input className="field mono" autoComplete="off" spellCheck={false} />
              </TextField>
            ) : null}
            <div className="dlg-actions">
              <Button className="btn ghost" autoFocus={!requirePhrase} onPress={() => { setValue(""); onClose(); }}>{t("common:cancel")}</Button>
              <Button className="btn pri danger" type="submit" isDisabled={!confirmed}>{t("sidebar.deleteConfirm")}</Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
