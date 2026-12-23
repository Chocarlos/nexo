// Controles del grafo (columna izquierda del board): estado, busqueda, nivel, relaciones,
// comunidades, consultas (predefinidas y guardadas) y la lista de nodos.
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button, Icon, IconButton, Pill, Segmented } from "../ui";
import { isDefaultFilter, toggleIn, type GraphStats } from "./graphLogic";
import { DEFAULT_FILTER, EDGE_KINDS, type GraphCommunity, type GraphEdgeKind, type GraphFilter, type GraphLevel, type GraphSnapshot, type SavedGraphQuery } from "./model";

const RISK_THRESHOLD = 0.6;

export interface GraphSidebarProps {
  readonly snapshot: GraphSnapshot;
  readonly stats: GraphStats;
  readonly filter: GraphFilter;
  readonly onFilter: (filter: GraphFilter) => void;
  readonly communities: readonly GraphCommunity[];
  readonly colorOfCommunity: (id: string) => string;
  readonly saved: readonly SavedGraphQuery[];
  readonly onSaveQuery: (name: string) => void;
  readonly onRemoveQuery: (id: string) => void;
  readonly persistFailed: boolean;
  readonly onRebuild?: () => void;
  readonly formatBuiltAt: (iso: string) => string;
  /** Lista de nodos (NodeList) que va al final. */
  readonly children: ReactNode;
  readonly nodeCount: number;
}

function sameFilter(a: GraphFilter, b: GraphFilter): boolean {
  return a.text === b.text && a.level === b.level && a.minRisk === b.minRisk && a.highlight === b.highlight
    && a.communities.length === b.communities.length && a.communities.every((id) => b.communities.includes(id))
    && a.edgeKinds.length === b.edgeKinds.length && a.edgeKinds.every((kind) => b.edgeKinds.includes(kind));
}

export function GraphSidebar({ snapshot, stats, filter, onFilter, communities, colorOfCommunity, saved, onSaveQuery, onRemoveQuery, persistFailed, onRebuild, formatBuiltAt, children, nodeCount }: GraphSidebarProps) {
  const { t } = useTranslation("graph");
  const base = useId().replace(/:/g, "-");
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState("");

  const submitName = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    onSaveQuery(name);
    setName("");
    setNaming(false);
  };

  const levels: ReadonlyArray<{ id: GraphLevel; label: string }> = [
    { id: "modules", label: t("level.modules") },
    { id: "classes", label: t("level.classes") },
    { id: "functions", label: t("level.functions") },
  ];
  const kindsPresent = EDGE_KINDS.filter((kind) => (stats.edgesByKind[kind] ?? 0) > 0 || filter.edgeKinds.includes(kind));

  return (
    <aside className="gr-side" aria-label={t("title")}>
      <h1 className="h2 gs-title">{t("title")}</h1>

      <div className="gs-box">
        <div className="gs-status">
          <Pill tone={snapshot.building ? "warn" : "ok"}>{snapshot.building ? t("summary.building") : t("summary.ready")}</Pill>
          <span className="meta">{[snapshot.backend, snapshot.contract ? t("summary.contract", { value: snapshot.contract }) : null].filter(Boolean).join(" · ")}</span>
        </div>
        <div className="gs-stats">
          <span><b className="num">{stats.nodes.toLocaleString()}</b> <span className="meta">{t("summary.nodes")}</span></span>
          <span><b className="num">{stats.edges.toLocaleString()}</b> <span className="meta">{t("summary.edges")}</span></span>
          <span><b className="num">{stats.modules.toLocaleString()}</b> <span className="meta">{t("summary.modules")}</span></span>
          <span title={snapshot.truncated ? t("summary.truncatedHint") : undefined}><b>{snapshot.truncated ? t("summary.truncated") : t("summary.complete")}</b></span>
        </div>
        {snapshot.builtAt ? <p className="meta">{t("summary.builtAt", { when: formatBuiltAt(snapshot.builtAt) })}</p> : null}
        {onRebuild ? <Button size="sm" icon="refresh" isDisabled={snapshot.building} onPress={onRebuild}>{t("rebuild")}</Button> : null}
      </div>

      <div className="gs-search">
        <label className="sr" htmlFor={`${base}-search`}>{t("search.label")}</label>
        <Icon name="search" />
        <input
          id={`${base}-search`}
          className="field"
          type="search"
          value={filter.text}
          placeholder={t("search.placeholder")}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => onFilter({ ...filter, text: event.target.value })}
        />
      </div>

      <Segmented aria-label={t("level.label")} options={levels} value={filter.level} onChange={(level) => onFilter({ ...filter, level })} className="gs-levels" />

      <p className="lbl gs-lbl">{t("relations.title")}</p>
      {kindsPresent.map((kind: GraphEdgeKind) => (
        <label key={kind} className="row gs-row" htmlFor={`${base}-rel-${kind}`}>
          <input
            id={`${base}-rel-${kind}`}
            type="checkbox"
            checked={filter.edgeKinds.includes(kind)}
            onChange={() => onFilter({ ...filter, edgeKinds: toggleIn(filter.edgeKinds, kind) })}
          />
          <span className="ttl">{t(`relations.${kind}`)}</span>
          <span className="meta num">{(stats.edgesByKind[kind] ?? 0).toLocaleString()}</span>
        </label>
      ))}

      <p className="lbl gs-lbl">{t("communities.title")}</p>
      {communities.length === 0 ? <p className="meta gs-pad">{t("communities.none")}</p> : null}
      {communities.map((community) => {
        const on = filter.communities.includes(community.id);
        return (
          <button
            key={community.id}
            type="button"
            className={`row gs-row${on ? " on" : ""}`}
            aria-pressed={on}
            aria-label={t("communities.filter", { name: community.title })}
            title={community.summary}
            onClick={() => onFilter({ ...filter, communities: toggleIn(filter.communities, community.id) })}
          >
            <span className="dot" style={{ background: colorOfCommunity(community.id), width: 9, height: 9 }} aria-hidden="true" />
            <span className="ttl">{community.title}</span>
            <span className="meta num">{(stats.byCommunity.get(community.id) ?? 0).toLocaleString()}</span>
          </button>
        );
      })}

      <p className="lbl gs-lbl">{t("queries.title")}</p>
      <button type="button" className={`row gs-row${filter.highlight === "entry" ? " on" : ""}`} aria-pressed={filter.highlight === "entry"} onClick={() => onFilter({ ...filter, highlight: filter.highlight === "entry" ? null : "entry" })}>
        <Icon name="door" size="s" /><span className="ttl">{t("queries.entry")}</span>
      </button>
      <button type="button" className={`row gs-row${filter.minRisk > 0 ? " on" : ""}`} aria-pressed={filter.minRisk > 0} onClick={() => onFilter({ ...filter, minRisk: filter.minRisk > 0 ? 0 : RISK_THRESHOLD })}>
        <Icon name="shield" size="s" /><span className="ttl">{t("queries.risk")}</span>
      </button>
      <button type="button" className={`row gs-row${filter.highlight === "nearCeiling" ? " on" : ""}`} aria-pressed={filter.highlight === "nearCeiling"} onClick={() => onFilter({ ...filter, highlight: filter.highlight === "nearCeiling" ? null : "nearCeiling" })}>
        <Icon name="target" size="s" /><span className="ttl">{t("queries.ceiling")}</span>
      </button>
      {saved.length > 0 ? <p className="lbl gs-lbl">{t("queries.saved")}</p> : null}
      {saved.map((query) => {
        const active = sameFilter(query.filter, filter);
        return (
          <div key={query.id} className="gs-saved">
            <button type="button" className={`row gs-row${active ? " on" : ""}`} aria-pressed={active} onClick={() => onFilter(query.filter)}>
              <Icon name="chain" size="s" /><span className="ttl">{query.name}</span>
            </button>
            <IconButton icon="x" size="xs" label={t("queries.remove", { name: query.name })} onPress={() => onRemoveQuery(query.id)} />
          </div>
        );
      })}
      {naming ? (
        <form className="gs-name" onSubmit={submitName}>
          <label className="sr" htmlFor={`${base}-qname`}>{t("queries.nameLabel")}</label>
          <input id={`${base}-qname`} className="field" value={name} maxLength={80} autoFocus placeholder={t("queries.namePlaceholder")} onChange={(event) => setName(event.target.value)} onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); setNaming(false); } }} />
          <Button size="sm" variant="primary" type="submit" isDisabled={!name.trim()}>{t("queries.confirm")}</Button>
          <Button size="sm" variant="ghost" onPress={() => setNaming(false)}>{t("queries.cancel")}</Button>
        </form>
      ) : (
        <button type="button" className="row gs-row" onClick={() => setNaming(true)}>
          <Icon name="plus" size="s" /><span className="ttl">{t("queries.save")}</span>
        </button>
      )}
      {persistFailed ? <p className="meta gs-pad" role="status">{t("queries.persistFailed")}</p> : null}
      {!isDefaultFilter(filter) ? (
        <button type="button" className="row gs-row" onClick={() => onFilter({ ...DEFAULT_FILTER, level: filter.level })}>
          <Icon name="filter" size="s" /><span className="ttl">{t("queries.reset")}</span>
        </button>
      ) : null}

      <p className="lbl gs-lbl">{t("nodes.title")} <span className="meta num">{t("nodes.count", { count: nodeCount })}</span></p>
      {children}
    </aside>
  );
}
