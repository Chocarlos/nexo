// Paleta global de comandos (Ctrl K / Cmd K y boton de la barra superior). Es un
// contenido con patron combobox + listbox: el foco queda en el campo y la opcion
// activa se anuncia con aria-activedescendant. AppShell contiene el dialogo incluso
// durante la carga diferida y devuelve el foco al cerrar.
// No interfiere con IME (Enter en composicion no ejecuta), ni con otros dialogos
// (el atajo de AppShell no se dispara dentro de un [role=dialog]) ni con aprobaciones.
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../../store";
import { selectCanGoBack, selectCanGoForward, useUiStore } from "../../uiStore";
import { Kbd } from "../../ui";
import { Ic } from "../Ic";
import {
  buildPaletteItems, filterPaletteItems, groupPaletteItems, type PaletteConversation, type PaletteItem, type Translate,
} from "./paletteModel";

export function GlobalPalette() {
  const setOpen = useUiStore((s) => s.setPaletteOpen);
  return <PaletteBody onClose={() => setOpen(false)} />;
}

function firstEnabled(items: readonly PaletteItem[], from = 0, step = 1): number {
  for (let offset = 0; offset < items.length; offset += 1) {
    const index = (((from + offset * step) % items.length) + items.length) % items.length;
    if (!items[index].disabledReason) return index;
  }
  return -1;
}

function PaletteBody({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation("shell");
  const translate = t as unknown as Translate;
  const baseId = useId();
  const listId = `${baseId}-list`;
  const helpId = `${baseId}-help`;
  const optionId = (index: number) => `${baseId}-opt-${index}`;
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);

  const order = useNexoStore((s) => s.conversationOrder);
  const byId = useNexoStore((s) => s.conversationsById);
  const activeId = useNexoStore((s) => s.activeConversationId);
  const activateConversation = useNexoStore((s) => s.activateConversation);
  const createConversation = useNexoStore((s) => s.createConversation);
  const panelOpen = useUiStore((s) => s.panelOpen || s.panelOverlayOpen);
  const canBack = useUiStore(selectCanGoBack);
  const canForward = useUiStore(selectCanGoForward);
  const hasCustomLayout = useUiStore((s) => s.sidebarWidth !== null || s.panelWidth !== null);

  const conversations = useMemo<PaletteConversation[]>(
    () => order
      .map((id) => byId[id]?.summary)
      .filter((summary): summary is NonNullable<typeof summary> => summary !== undefined)
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
      .map((summary) => ({ id: summary.conversation_id, title: summary.title, project: summary.project_id, archived: summary.archived_at !== null })),
    [order, byId],
  );

  const items = useMemo(() => {
    const ui = useUiStore.getState();
    return buildPaletteItems({
      t: translate,
      hasActiveConversation: activeId !== null,
      panelOpen,
      canBack,
      canForward,
      hasCustomLayout,
      conversations,
      navigate: ui.navigate,
      createConversation,
      activateConversation,
      toggleSidebar: ui.toggleSidebar,
      back: ui.back,
      forward: ui.forward,
      setPanelTab: ui.setPanelTab,
      closePanel: () => ui.togglePanel(false),
      resetLayout: () => { ui.setColumnWidth("sidebar", null); ui.setColumnWidth("panel", null); },
    });
  }, [translate, activeId, panelOpen, canBack, canForward, hasCustomLayout, conversations, createConversation, activateConversation]);

  const sections = useMemo(() => groupPaletteItems(filterPaletteItems(items, query), query), [items, query]);
  const flat = useMemo(() => sections.flatMap((section) => section.items), [sections]);
  const enabledCount = flat.filter((item) => !item.disabledReason).length;

  // Nueva consulta: la seleccion vuelve a la primera opcion ejecutable.
  useEffect(() => { setActive(Math.max(0, firstEnabled(flat))); }, [query]); // eslint-disable-line react-hooks/exhaustive-deps
  const current = flat[active];

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[id="${optionId(active)}"]`)?.scrollIntoView?.({ block: "nearest" });
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = (item: PaletteItem | undefined) => {
    if (!item || item.disabledReason) return;
    onClose();
    item.run();
    // Si la accion cambio de pantalla, el elemento que tenia el foco puede haber desaparecido:
    // el foco pasa al contenido principal en vez de quedar en <body>.
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        const focused = document.activeElement;
        if (!focused || focused === document.body) document.getElementById("content")?.focus();
      });
    });
  };

  const move = (direction: 1 | -1) => {
    if (flat.length === 0) return;
    const next = firstEnabled(flat, active + direction, direction);
    if (next >= 0) setActive(next);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "ArrowDown") { event.preventDefault(); move(1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); move(-1); }
    else if (event.key === "Enter") { event.preventDefault(); run(current); }
  };

  let optionIndex = -1;
  return (
    <div className="palette">
      <div className="palette-field">
        <Ic name="search" />
        <input
          className="palette-input"
          type="text"
          role="combobox"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          aria-label={t("palette.input")}
          aria-expanded="true"
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={current && !current.disabledReason ? optionId(active) : undefined}
          aria-describedby={helpId}
          placeholder={t("palette.placeholder")}
          value={query}
          onChange={(event) => setQuery(event.currentTarget.value)}
          onKeyDown={onKeyDown}
        />
        <Kbd>Esc</Kbd>
      </div>
      <p id={helpId} className="sr">{t("palette.help")}</p>
      <div role="status" className="sr">
        {flat.length === 0 ? t("palette.empty", { query: query.trim() }) : t("palette.resultsCount", { count: enabledCount })}
      </div>
      {/* Mantener el foco en el campo al pulsar una opcion con el raton. */}
      <div id={listId} ref={listRef} role="listbox" aria-label={t("palette.list")} className="palette-list" onMouseDown={(event) => event.preventDefault()}>
        {flat.length === 0 ? (
          <p className="palette-empty" aria-hidden="true">{t("palette.empty", { query: query.trim() })}</p>
        ) : sections.map((section) => (
          <div key={section.group} role="group" aria-label={t(`palette.groups.${section.group}`)} className="palette-group">
            <div className="palette-gh" aria-hidden="true">{t(`palette.groups.${section.group}`)}</div>
            {section.items.map((item) => {
              optionIndex += 1;
              const index = optionIndex;
              const disabled = Boolean(item.disabledReason);
              return (
                <div
                  key={item.id}
                  id={optionId(index)}
                  role="option"
                  aria-selected={index === active}
                  aria-disabled={disabled || undefined}
                  className={`palette-opt${index === active ? " on" : ""}${disabled ? " off" : ""}`}
                  onMouseMove={() => { if (!disabled && index !== active) setActive(index); }}
                  onClick={() => run(item)}
                >
                  <Ic name={item.icon} />
                  <span className="palette-lab">{item.label}</span>
                  {disabled ? <span className="palette-why">{t("palette.disabledPrefix", { reason: item.disabledReason })}</span> : null}
                  {item.shortcut && !disabled ? <Kbd>{item.shortcut}</Kbd> : null}
                </div>
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}
