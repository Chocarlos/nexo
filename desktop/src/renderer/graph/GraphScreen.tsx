// GraphScreen presenta snapshots; RuntimeGraphScreen conecta las acciones al bridge.
// Sin snapshot conserva la consulta por archivo para runtimes sin code_graph.
import "./graph.css";
import { useCallback, useMemo, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Button, Icon } from "../ui";
import { downloadJson, safeFileName } from "./exportFile";
import { GraphCanvas } from "./GraphCanvas";
import { GraphSidebar } from "./GraphSidebar";
import { GraphImpactPanel, type GetRuntimeImpact } from "./GraphImpactPanel";
import {
  addSavedQuery,
  askLocally,
  askPath,
  buildSymbolIndex,
  computeImpact,
  exportSubgraph,
  graphStats,
  loadSavedQueries,
  matchingIds,
  persistSavedQueries,
  projectGraph,
  relationMap,
  removeSavedQuery,
  DEFAULT_SUBGRAPH_CAP,
  type StorageLike,
} from "./graphLogic";
import { Inspector } from "./Inspector";
import { computeLayout } from "./layout";
import { DEFAULT_FILTER, type GraphAnswer, type GraphCommunity, type GraphFilter, type GraphNodeData, type GraphSnapshot, type GraphSubgraphExport } from "./model";
import { NodeList } from "./NodeList";
import type { RuntimeLookupPort } from "./runtimeLookup";
import { UnavailableView } from "./UnavailableView";

const FALLBACK_COLORS = ["var(--acc)", "var(--ok)", "var(--warn)", "var(--bad)", "var(--tx2)", "var(--tx3)"];

export interface GraphScreenProps {
  /** Grafo entregado por el runtime. Sin el, la pantalla muestra «No disponible todavia». */
  readonly snapshot?: GraphSnapshot | null;
  readonly loading?: boolean;
  /** Motivo del fallo al leer el grafo (si el runtime lo informo). */
  readonly error?: string | null;
  readonly onRetry?: () => void;
  /** Reconstruir el grafo; sin el, el boton no se pinta. */
  readonly onRebuild?: () => void;
  /** «Pregunta al grafo» respondida por el runtime; sin el, se calcula en local a partir del snapshot. */
  readonly onAskGraph?: (question: string, context: { selectedId: string | null }) => Promise<GraphAnswer> | GraphAnswer;
  /** Exportar subgrafo; sin el, se descarga un JSON en el equipo. */
  readonly onExportSubgraph?: (subgraph: GraphSubgraphExport) => void | GraphSubgraphExport | Promise<void | GraphSubgraphExport>;
  readonly onOpenFile?: (path: string) => void;
  readonly onRunTests?: (tests: readonly string[]) => void;
  readonly onUseAsContext?: (nodeId: string) => void;
  readonly onGetImpact?: GetRuntimeImpact;
  /** Consulta real por archivo en el estado no disponible (inyectable); `null` la oculta. */
  readonly lookup?: RuntimeLookupPort | null;
  /** Almacenamiento de las consultas guardadas; por defecto localStorage. `null` las desactiva. */
  readonly storage?: StorageLike | null;
  /** Tope de nodos del subgrafo exportado (GraphConfig.subgraph_export_cap = 50). */
  readonly subgraphCap?: number;
  readonly initialSelectedId?: string | null;
}

function defaultStorage(): StorageLike | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

export function GraphScreen({ snapshot, loading, error, onRetry, lookup, ...rest }: GraphScreenProps) {
  const { t } = useTranslation("graph");
  if (loading) return <div className="gr gr-state"><p className="meta" role="status">{t("loading")}</p></div>;
  if (error) {
    return (
      <div className="gr gr-state">
        <div className="gr-unavailable-card" role="alert">
          <h1 className="h2">{t("error.title")}</h1>
          <p className="meta">{error}</p>
          {onRetry ? <Button onPress={onRetry}>{t("error.retry")}</Button> : null}
        </div>
      </div>
    );
  }
  if (!snapshot) return <div className="gr gr-state"><UnavailableView lookup={lookup} /></div>;
  if (snapshot.nodes.length === 0) {
    return (
      <div className="gr gr-state">
        <div className="gr-unavailable-card">
          <h1 className="h2">{t("empty.title")}</h1>
          <p className="meta">{t("empty.body")}</p>
          {rest.onRebuild ? <Button icon="refresh" onPress={rest.onRebuild}>{t("rebuild")}</Button> : null}
        </div>
      </div>
    );
  }
  return <GraphWorkspace snapshot={snapshot} {...rest} />;
}

type WorkspaceProps = Omit<GraphScreenProps, "snapshot" | "loading" | "error" | "onRetry" | "lookup"> & { readonly snapshot: GraphSnapshot };

interface Answer { readonly text: string; readonly source: "local" | "runtime" | "error"; readonly ids: ReadonlySet<string>; readonly usesModel?: boolean; readonly truncated?: boolean }

function GraphWorkspace({ snapshot, onRebuild, onAskGraph, onExportSubgraph, onOpenFile, onRunTests, onUseAsContext, onGetImpact, storage, subgraphCap = DEFAULT_SUBGRAPH_CAP, initialSelectedId = null }: WorkspaceProps) {
  const { t, i18n } = useTranslation("graph");
  const store = storage === undefined ? defaultStorage() : storage;
  const [filter, setFilter] = useState<GraphFilter>(DEFAULT_FILTER);
  const [selectedId, setSelectedId] = useState<string | null>(initialSelectedId);
  const [saved, setSaved] = useState(() => loadSavedQueries(store));
  const [persistFailed, setPersistFailed] = useState(false);
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [exportNote, setExportNote] = useState<string | null>(null);
  const askToken = useRef(0);
  const exporting = useRef(false);
  const selectedRef = useRef(selectedId); selectedRef.current = selectedId;

  // ───── Datos derivados ─────
  const stats = useMemo(() => graphStats(snapshot), [snapshot]);
  const symbols = useMemo(() => buildSymbolIndex(snapshot), [snapshot]);
  const communities = useMemo<GraphCommunity[]>(() => {
    const declared = snapshot.communities ?? [];
    const known = new Set(declared.map((community) => community.id));
    const extra = [...stats.byCommunity.keys()].filter((id) => !known.has(id)).sort().map((id) => ({ id, title: id }));
    return [...declared, ...extra];
  }, [snapshot, stats]);
  const colorOfCommunity = useCallback((id: string) => {
    const index = communities.findIndex((community) => community.id === id);
    return communities[index]?.color ?? FALLBACK_COLORS[(index < 0 ? 0 : index) % FALLBACK_COLORS.length];
  }, [communities]);
  const colorOf = useCallback((node: GraphNodeData) => (node.community ? colorOfCommunity(node.community) : "var(--tx3)"), [colorOfCommunity]);

  const projection = useMemo(() => projectGraph(snapshot, filter.level, filter.edgeKinds), [snapshot, filter.level, filter.edgeKinds]);
  const positions = useMemo(() => computeLayout(projectGraph(snapshot, filter.level, []).nodes), [snapshot, filter.level]);
  const matching = useMemo(() => matchingIds(projection, filter), [projection, filter]);
  const filterActive = filter.text !== "" || filter.communities.length > 0 || filter.minRisk > 0 || filter.highlight !== null;
  const dimmed = useMemo<ReadonlySet<string> | null>(() => (filterActive ? new Set(projection.nodes.filter((node) => !matching.has(node.id)).map((node) => node.id)) : null), [filterActive, projection, matching]);
  const listItems = useMemo(() => {
    const visible = filterActive ? projection.nodes.filter((node) => matching.has(node.id)) : [...projection.nodes];
    return visible.sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
  }, [filterActive, projection, matching]);

  const selectedNode = selectedId ? symbols.byId.get(selectedId) ?? null : null;
  const impact = useMemo(() => (selectedNode && projection.byId.has(selectedNode.id) ? computeImpact(projection, selectedNode.id) : null), [selectedNode, projection]);
  const relation = useMemo(() => relationMap(projection, impact), [projection, impact]);
  const community = selectedNode?.community ? communities.find((item) => item.id === selectedNode.community) ?? null : null;

  // ───── Acciones ─────
  const select = useCallback((id: string | null) => {
    setSelectedId(id);
    setExportNote(null);
  }, []);

  const updateFilter = (next: GraphFilter) => setFilter(next);

  const saveQuery = (name: string) => {
    const next = addSavedQuery(saved, name, filter, () => `q-${Date.now().toString(36)}-${saved.length}`);
    setSaved(next);
    setPersistFailed(!persistSavedQueries(store, next) && store !== null);
  };
  const removeQuery = (id: string) => {
    const next = removeSavedQuery(saved, id);
    setSaved(next);
    setPersistFailed(!persistSavedQueries(store, next) && store !== null);
  };

  const exportSelected = async () => {
    if (!selectedNode || exporting.current) return;
    exporting.current = true;
    const selected = selectedNode.id;
    setExportNote(null);
    try {
      let sub = exportSubgraph(snapshot, selected, subgraphCap);
      if (onExportSubgraph) {
        const result = onExportSubgraph(sub);
        // Preserve synchronous callbacks used by previews and local integrations.
        const exported = result instanceof Promise ? await result : result;
        if (exported) sub = exported;
      } else if (!downloadJson(`grafo-${safeFileName(selectedNode.name)}.json`, sub)) throw new Error("download-failed");
      if (selectedRef.current === selected) setExportNote(sub.truncated ? t("inspector.actions.exportTruncated", { count: sub.nodes.length }) : t("inspector.actions.exported", { count: sub.nodes.length }));
    } catch {
      if (selectedRef.current === selected) setExportNote(t("inspector.actions.exportFailed"));
    } finally { exporting.current = false; }
  };

  const nameOf = (id: string) => symbols.byId.get(id)?.name ?? id;
  const submitAsk = async (event: FormEvent) => {
    event.preventDefault();
    const text = question.trim();
    if (!text || asking) return;
    const mine = ++askToken.current;
    if (onAskGraph) {
      setAsking(true);
      try {
        const result = await onAskGraph(text, { selectedId });
        if (askToken.current !== mine) return;
        setAnswer({ text: result.text, source: result.source ?? "runtime", ids: new Set(result.nodeIds ?? []), usesModel: result.usesModel, truncated: result.truncated });
      } catch (failure) {
        if (askToken.current !== mine) return;
        setAnswer({ text: t("ask.failed", { message: failure instanceof Error ? failure.message : "error" }), source: "error", ids: new Set() });
      } finally {
        if (askToken.current === mine) setAsking(false);
      }
      return;
    }
    const pathQuestion = askPath(projection, text);
    if (pathQuestion) {
      const names = { from: nameOf(pathQuestion.from), to: nameOf(pathQuestion.to) };
      setAnswer(pathQuestion.path
        ? { text: t("ask.path", { ...names, steps: pathQuestion.path.map(nameOf).join(" → ") }), source: "local", ids: new Set(pathQuestion.path) }
        : { text: t("ask.noPath", names), source: "local", ids: new Set() });
      return;
    }
    const local = askLocally(projection, text, selectedId);
    if (local.nodeId && local.impact) {
      const nodeIds = new Set([local.nodeId, ...local.impact.chain, ...local.impact.affectedTests]);
      select(local.nodeId);
      setAnswer({ text: t("ask.impact", { name: nameOf(local.nodeId), dependents: local.impact.dependents.length, chain: local.impact.chain.length, tests: local.impact.affectedTests.length }), source: "local", ids: nodeIds });
    } else {
      setAnswer({ text: t("ask.notFound"), source: "local", ids: new Set() });
    }
  };

  const formatBuiltAt = (iso: string): string => {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(i18n.language);
  };

  const announce = selectedNode
    ? t("announce.selected", { name: selectedNode.name, dependents: impact?.dependents.length ?? 0, chain: impact?.chain.length ?? 0 })
    : "";

  return (
    <div className="gr">
      <GraphSidebar
        snapshot={snapshot}
        stats={stats}
        filter={filter}
        onFilter={updateFilter}
        communities={communities}
        colorOfCommunity={colorOfCommunity}
        saved={saved}
        onSaveQuery={saveQuery}
        onRemoveQuery={removeQuery}
        persistFailed={persistFailed}
        onRebuild={onRebuild}
        formatBuiltAt={formatBuiltAt}
        nodeCount={listItems.length}
      >
        {listItems.length === 0 ? (
          <p className="meta gs-pad">{t("nodes.empty")}</p>
        ) : (
          <NodeList items={listItems} selectedId={selectedId} relation={relation} colorOf={colorOf} onSelect={select} label={t("nodes.list")} />
        )}
      </GraphSidebar>

      <section className="gr-main" aria-label={t("title")} onKeyDown={(event) => { if (event.key === "Escape" && selectedId && (event.target as HTMLElement).tagName !== "INPUT") select(null); }}>
        <GraphCanvas
          nodes={projection.nodes}
          edges={projection.edges}
          positions={positions}
          relation={relation}
          selectedId={selectedNode?.id ?? null}
          dimmed={dimmed}
          highlighted={answer && answer.ids.size > 0 ? answer.ids : null}
          colorOf={colorOf}
          onSelect={select}
          fitKey={`${filter.level}|${snapshot.nodes.length}|${snapshot.edges.length}`}
        >
          <form className="ask" onSubmit={submitAsk}>
            <Icon name="graph" />
            <label className="sr" htmlFor="graph-ask">{t("ask.label")}</label>
            <input
              id="graph-ask"
              value={question}
              placeholder={selectedNode ? t("ask.placeholder", { name: selectedNode.name }) : t("ask.placeholderNone")}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setQuestion(event.target.value)}
            />
            <Button variant="primary" size="sm" type="submit" isDisabled={!question.trim() || asking}>{asking ? t("ask.asking") : t("ask.action")}</Button>
          </form>
          {answer ? (
            <div className={`gr-answer${answer.source === "error" ? " bad" : ""}`} role="status">
              <p>{answer.text}</p>
              {answer.truncated ? <p className="meta">{t("runtime.answerPartial")}</p> : null}
              <div className="gr-answer-foot">
                {answer.usesModel === false ? <span className="meta">{t("runtime.queryLocal")}</span> : answer.source === "local" ? <span className="meta">{t("ask.local")}</span> : <span />}
                <button type="button" className="ib xs" aria-label={t("ask.dismiss")} onClick={() => setAnswer(null)}><Icon name="x" size="s" /></button>
              </div>
            </div>
          ) : null}
          <div className="legend" role="group" aria-label={t("canvas.legend.label")}>
            <span><i className="lg-line acc" />{t("canvas.legend.uses")}</span>
            <span><i className="lg-line warn" />{t("canvas.legend.usedBy")}</span>
            <span><i className="lg-line tst" />{t("canvas.legend.tested")}</span>
          </div>
        </GraphCanvas>
        <p className="sr" role="status" aria-live="polite">{announce}</p>
      </section>

      <Inspector
        node={selectedNode}
        impact={impact}
        byId={symbols.byId}
        symbols={symbols}
        community={community}
        colorOf={colorOf}
        onSelect={select}
        onExport={exportSelected}
        exportNote={exportNote}
        onOpenFile={onOpenFile}
        onRunTests={onRunTests}
        onUseAsContext={onUseAsContext}
        runtimeImpact={selectedNode && onGetImpact ? <GraphImpactPanel key={selectedNode.path} path={selectedNode.path} getImpact={onGetImpact} /> : undefined}
      />
    </div>
  );
}
