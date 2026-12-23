import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { getBridge } from "../bridge";
import { Button, Icon, Pill } from "../ui";
import type { LibraryView, PublicCommandDescriptor } from "../../shared/protocol";
import { LibraryCatalogs } from "./LibraryCatalogs";
import "./library.css";

// Pantalla Biblioteca. Los comandos llegan por `commands.catalog`; skills, extras, plugins y MCP
// por `library.get` (feature `library_view`, ver RuntimeLibraryScreen) como prop `catalog`. Sin esa
// feature se muestran como «No disponible todavía» y sin acciones.
type Section = "all" | "skills" | "extras" | "plugins" | "commands" | "mcp" | "hooks";
const SECTIONS: Section[] = ["all", "skills", "extras", "plugins", "commands", "mcp", "hooks"];
// Referencia estable: el selector no debe crear un array nuevo en cada lectura del store.
const NO_COMMANDS: readonly PublicCommandDescriptor[] = [];

export interface LibraryCatalogState {
  view: LibraryView | null;
  loading: boolean;
  error: string | null;
  togglingSkill: string | null;
  onRefresh: () => void;
  onToggleSkill: (skillId: string, enabled: boolean) => void;
  actions?: ReactNode;
}

/** Por qué la pantalla no tiene catálogo cuando no hay petición en curso: el motor no está listo, falta una conversación o el bridge no ofrece la vista. */
export type LibraryUnavailable = "offline" | "noConversation" | "unsupported";

export function LibraryScreen({ catalog, unavailable = "unsupported" }: { catalog?: LibraryCatalogState; unavailable?: LibraryUnavailable } = {}) {
  const { t } = useTranslation("library");
  const activeId = useNexoStore((state) => state.activeConversationId);
  const commands = useNexoStore((state) => activeId ? state.conversationsById[activeId]?.commands ?? NO_COMMANDS : NO_COMMANDS);
  const sidecarState = useNexoStore((state) => state.sidecarState);
  const [section, setSection] = useState<Section>("all");
  const [query, setQuery] = useState("");

  useEffect(() => {
    if (activeId && sidecarState === "ready") getBridge()?.listCommands(activeId);
  }, [activeId, sidecarState]);

  const visibleCommands = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return commands.filter((command) => !needle || `${command.name} ${command.description} ${command.usage} ${command.keywords.join(" ")}`.toLocaleLowerCase().includes(needle));
  }, [commands, query]);
  const show = (id: Section) => section === "all" || section === id;
  const hasQuery = query.trim().length > 0;
  // El motivo sale del estado real de la petición: «el bridge no expone» solo es cierto si el motor está listo y no anuncia la vista.
  const reason = catalog ? (catalog.error ? "failed" : "loading") : unavailable;
  const detail = (section: "skills" | "extras" | "plugins" | "mcp" | "hooks") => (reason === "unsupported" ? t(`${section}Unavailable`) : t(`reason.${reason}`));
  const pill = reason === "loading" ? t("loading") : t("empty");

  return (
    <div className="library">
      <aside className="subnav library-side" aria-label={t("navLabel")}>
        <h1 className="subnav-title" id="library-title">{t("title")}</h1>
        <label className="sr" htmlFor="library-search">{t("searchLabel")}</label>
        <div className="library-search"><Icon name="search" /><input id="library-search" className="field" type="search" placeholder={t("searchPlaceholder")} value={query} onChange={(event) => setQuery(event.currentTarget.value)} /></div>
        <nav aria-label={t("navLabel")}>
          {SECTIONS.map((id) => <button key={id} type="button" className="row" aria-current={section === id ? "page" : undefined} onClick={() => setSection(id)}><span className="ttl">{t(`sections.${id}`)}</span>{id === "commands" && commands.length > 0 ? <span className="meta">{commands.length}</span> : null}</button>)}
        </nav>
      </aside>
      <section className="main" aria-labelledby="library-title">
        <div key={section} className="page library-page enter-screen" aria-busy={catalog?.loading || undefined}>
          {catalog ? (
            <div className="library-catalog-head">
              {catalog.view ? <span className="meta mono">{catalog.view.project_root}</span> : <span className="meta" role="status">{catalog.loading ? t("loading") : t("empty")}</span>}
              <Button size="sm" isDisabled={catalog.loading} onPress={catalog.onRefresh}>{catalog.loading ? t("loading") : t("refresh")}</Button>
            </div>
          ) : null}
          {catalog?.error ? <p className="library-error" role="alert">{t("loadFailed", { detail: catalog.error })}</p> : null}
          {catalog?.actions}
          {catalog?.view ? (
            <LibraryCatalogs view={catalog.view} query={query} show={show} togglingSkill={catalog.togglingSkill} onToggleSkill={catalog.onToggleSkill} onRefresh={catalog.onRefresh} />
          ) : (
            <>
              {show("skills") ? <EmptySection id="skills" icon="library" title={t("skillsTitle")} detail={detail("skills")} empty={pill} /> : null}
              {show("extras") ? <EmptySection id="extras" icon="box" title={t("extrasTitle")} detail={detail("extras")} empty={pill} /> : null}
              {show("plugins") ? <EmptySection id="plugins" icon="terminal" title={t("pluginsTitle")} detail={detail("plugins")} empty={pill} /> : null}
              {show("hooks") ? <EmptySection id="hooks" icon="terminal" title={t("hooksTitle")} detail={detail("hooks")} empty={pill} /> : null}
            </>
          )}
          {show("commands") ? <CommandsSection commands={visibleCommands} total={commands.length} hasConversation={activeId !== null} hasQuery={hasQuery} /> : null}
          {!catalog?.view && show("mcp") ? <EmptySection id="mcp" icon="plug" title={t("mcpTitle")} detail={detail("mcp")} empty={pill} /> : null}
          <p className="meta library-note">{catalog?.view ? t("catalogNote") : t(reason === "unsupported" ? "bridgeNote" : "pendingNote")}</p>
        </div>
      </section>
    </div>
  );
}

function EmptySection({ id, icon, title, detail, empty }: { id: string; icon: "library" | "box" | "terminal" | "plug"; title: string; detail: string; empty: string }) {
  return <section className="library-section" aria-labelledby={`library-${id}`}><header className="library-section-head"><Icon name={icon} /><h2 className="h1" id={`library-${id}`}>{title}</h2></header><div className="card library-empty"><Pill>{empty}</Pill><p>{detail}</p></div></section>;
}

function CommandsSection({ commands, total, hasConversation, hasQuery }: { commands: readonly PublicCommandDescriptor[]; total: number; hasConversation: boolean; hasQuery: boolean }) {
  const { t } = useTranslation("library");
  return <section className="library-section" aria-labelledby="library-commands"><header className="library-section-head"><Icon name="terminal" /><h2 className="h1" id="library-commands">{t("commandsTitle")}</h2></header><p className="meta">{t("commandHint")}</p>
    {!hasConversation ? <div className="card library-empty"><Pill>{t("empty")}</Pill><p>{t("commandUnavailable")}</p></div> : total === 0 ? <div className="card library-empty"><Pill>{t("empty")}</Pill><p>{t("commandsEmpty")}</p></div> : commands.length === 0 && hasQuery ? <div className="card library-empty"><Pill>{t("empty")}</Pill><p>{t("noResults")}</p></div> : null}
    {commands.length > 0 ? <div className="card library-command-list">{commands.map((command) => <article className="library-command" key={command.name}><div className="library-command-copy"><div className="library-command-name"><code className="mono">{command.usage || command.name}</code><Pill tone={command.available ? "ok" : "mut"}>{command.available ? t("available") : t("unavailable")}</Pill></div><p>{command.description}</p><span className="meta">{command.arguments.length ? t("arguments", { value: command.arguments.join(", ") }) : t("noArguments")}</span></div></article>)}</div> : null}
  </section>;
}
