// Inspector del nodo seleccionado (panel derecho del board): comunidad y riesgo, metricas
// de impacto (dependientes directos, cadena, dependencias, tests), techo de arquitectura
// y pestanas Impacto / Llamadas / Tests / Simbolos. Solo muestra lo que el snapshot trae:
// el riesgo, el techo de lineas y los tests aparecen unicamente si el dato existe.
import { useMemo, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button, Icon, Pill, Tab, TabList, TabPanel, Tabs, type PillTone } from "../ui";
import { callsFor, ceilingRatio, NEAR_CEILING, type Impact, type SymbolIndex } from "./graphLogic";
import type { GraphCommunity, GraphNodeData } from "./model";

const LIST_CAP = 80;

export interface InspectorProps {
  readonly node: GraphNodeData | null;
  /** null si el nodo no esta en la proyeccion actual (otro nivel o filtro de aristas). */
  readonly impact: Impact | null;
  readonly byId: ReadonlyMap<string, GraphNodeData>;
  readonly symbols: SymbolIndex;
  readonly community: GraphCommunity | null;
  readonly colorOf: (node: GraphNodeData) => string;
  readonly onSelect: (id: string) => void;
  readonly onExport: () => void;
  /** Resultado de la ultima exportacion, para anunciarlo. */
  readonly exportNote: string | null;
  readonly onOpenFile?: (path: string) => void;
  readonly onRunTests?: (tests: readonly string[]) => void;
  readonly onUseAsContext?: (id: string) => void;
  readonly runtimeImpact?: ReactNode;
}

function riskTone(score: number): { level: "low" | "medium" | "high"; tone: PillTone } {
  if (score >= 0.67) return { level: "high", tone: "warn" };
  if (score >= 0.34) return { level: "medium", tone: "acc" };
  return { level: "low", tone: "ok" };
}

function IdList({ ids, byId, colorOf, onSelect, empty }: { readonly ids: readonly string[]; readonly byId: ReadonlyMap<string, GraphNodeData>; readonly colorOf: (node: GraphNodeData) => string; readonly onSelect: (id: string) => void; readonly empty?: string }) {
  const { t } = useTranslation("graph");
  if (ids.length === 0) return empty ? <p className="meta">{empty}</p> : null;
  return (
    <div className="gi-list">
      {ids.slice(0, LIST_CAP).map((id) => {
        const node = byId.get(id);
        return (
          <button key={id} type="button" className="row" title={id} onClick={() => node && onSelect(id)} disabled={!node}>
            <span className="dot" style={{ background: node ? colorOf(node) : "var(--tx3)" }} aria-hidden="true" />
            <span className="ttl mono"><bdi>{node ? node.id : id}</bdi></span>
          </button>
        );
      })}
      {ids.length > LIST_CAP ? <p className="meta">{t("inspector.more", { count: ids.length - LIST_CAP })}</p> : null}
    </div>
  );
}

export function Inspector({ node, impact, byId, symbols, community, colorOf, onSelect, onExport, exportNote, onOpenFile, onRunTests, onUseAsContext, runtimeImpact }: InspectorProps) {
  const { t } = useTranslation("graph");
  const calls = useMemo(() => (node ? callsFor(symbols, node) : null), [symbols, node]);
  const siblings = useMemo(() => (node ? (symbols.symbolsByPath.get(node.path) ?? []).filter((symbol) => symbol.id !== node.id) : []), [symbols, node]);

  if (!node) {
    return (
      <aside className="gr-pane" aria-label={t("inspector.label")}>
        <p className="meta gr-pane-empty">{t("inspector.select")}</p>
      </aside>
    );
  }

  const risk = typeof node.riskScore === "number" ? riskTone(node.riskScore) : null;
  const ratio = ceilingRatio(node);
  const description = node.description ?? community?.summary ?? null;
  const tests = impact?.tests ?? [];

  return (
    <aside className="gr-pane" aria-label={t("inspector.label")}>
      <div className="gi-head">
        <div className="gi-pills">
          <Pill tone="mut">
            <span className="dot" style={{ background: colorOf(node) }} aria-hidden="true" />
            {community?.title ?? t("inspector.community")}
          </Pill>
          <Pill tone="mut">{t(`nodes.kind.${node.kind}`)}</Pill>
          {risk ? <Pill tone={risk.tone}>{t("inspector.risk.label", { level: t(`inspector.risk.${risk.level}`) })}</Pill> : null}
        </div>
        <p className="mono gi-path">{node.id}</p>
        {description ? <p className="gi-desc">{description}</p> : null}
      </div>

      <div className="gi-body">
        {runtimeImpact}
        {impact ? (
          <dl className="met">
            <div><dt className="meta">{t("inspector.metrics.dependents")}</dt><dd><b className="num">{impact.dependents.length}</b></dd></div>
            <div><dt className="meta">{t("inspector.metrics.chain")}</dt><dd><b className="num">{impact.chain.length}{impact.truncated ? "+" : ""}</b></dd></div>
            <div><dt className="meta">{t("inspector.metrics.uses")}</dt><dd><b className="num">{impact.dependencies.length}</b></dd></div>
            <div><dt className="meta">{t("inspector.metrics.tests")}</dt><dd><b className="num">{impact.tests.length}</b></dd></div>
          </dl>
        ) : (
          <p className="meta">{t("inspector.notInLevel")}</p>
        )}
        {impact?.truncated ? <p className="meta">{t("inspector.chainTruncated")}</p> : null}

        {ratio !== null && node.loc != null && node.locCeiling != null ? (
          <div className="gi-ceiling">
            <div className="gi-ceiling-head">
              <span>{t("inspector.ceiling.title")}</span>
              <span className="mono meta">{t("inspector.ceiling.lines", { loc: node.loc, ceiling: node.locCeiling })}</span>
            </div>
            <div className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, Math.round(ratio * 100))} aria-label={t("inspector.ceiling.title")}>
              <i style={{ width: `${Math.min(100, ratio * 100)}%`, background: ratio >= NEAR_CEILING ? "var(--warn)" : "var(--accf)" }} />
            </div>
            {ratio >= NEAR_CEILING ? <p className="meta">{t("inspector.ceiling.near")}</p> : null}
            {node.locCeilingSource ? <p className="meta">{t("runtime.ceilingSource", { source: node.locCeilingSource })}</p> : null}
          </div>
        ) : null}
        {node.loc != null && ratio === null ? <p className="meta">{t("runtime.fileLines", { loc: node.loc })}</p> : null}

        <Tabs>
          <TabList aria-label={t("inspector.tabs.list")}>
            <Tab id="impact" label={t("inspector.tabs.impact")} />
            <Tab id="calls" label={t("inspector.tabs.calls")} />
            <Tab id="tests" label={t("inspector.tabs.tests")} count={impact?.affectedTests.length} />
            <Tab id="symbols" label={t("inspector.tabs.symbols")} />
          </TabList>
          <TabPanel id="impact">
            <p className="lbl">{t("inspector.usedBy")}</p>
            <IdList ids={impact?.dependents ?? []} byId={byId} colorOf={colorOf} onSelect={onSelect} empty={impact ? t("inspector.noUsedBy") : undefined} />
            {impact && impact.chain.length > impact.dependents.length ? (
              <>
                <p className="lbl">{t("inspector.chainList")}</p>
                <IdList ids={impact.chain.filter((id) => !impact.dependents.includes(id))} byId={byId} colorOf={colorOf} onSelect={onSelect} />
              </>
            ) : null}
            <p className="lbl">{t("inspector.uses")}</p>
            <IdList ids={impact?.dependencies ?? []} byId={byId} colorOf={colorOf} onSelect={onSelect} empty={impact ? t("inspector.noUses") : undefined} />
          </TabPanel>
          <TabPanel id="calls">
            <p className="lbl">{t("inspector.calledBy")}</p>
            <IdList ids={calls?.in ?? []} byId={byId} colorOf={colorOf} onSelect={onSelect} />
            <p className="lbl">{t("inspector.calls")}</p>
            <IdList ids={calls?.out ?? []} byId={byId} colorOf={colorOf} onSelect={onSelect} />
            {calls && calls.in.length === 0 && calls.out.length === 0 ? <p className="meta">{t("inspector.noCalls")}</p> : null}
            {calls?.heuristic ? <p className="meta">{t("inspector.callsHint")}</p> : null}
          </TabPanel>
          <TabPanel id="tests">
            <p className="lbl">{t("inspector.ownTests")}</p>
            <IdList ids={tests} byId={byId} colorOf={colorOf} onSelect={onSelect} empty={t("inspector.noTests")} />
            {impact && impact.affectedTests.length > tests.length ? (
              <>
                <p className="lbl">{t("inspector.affectedTests")}</p>
                <IdList ids={impact.affectedTests.filter((id) => !tests.includes(id))} byId={byId} colorOf={colorOf} onSelect={onSelect} />
              </>
            ) : null}
          </TabPanel>
          <TabPanel id="symbols">
            <p className="lbl">{t("inspector.symbols")}</p>
            <IdList ids={siblings.map((symbol) => symbol.id)} byId={byId} colorOf={colorOf} onSelect={onSelect} empty={t("inspector.noSymbols")} />
          </TabPanel>
        </Tabs>

        <div className="gi-actions">
          <Button size="sm" icon="ext" onPress={onExport}>{t("inspector.actions.export")}</Button>
          {onOpenFile ? <Button size="sm" variant="ghost" onPress={() => onOpenFile(node.path)}>{t("inspector.actions.openFile")}</Button> : null}
          {onUseAsContext ? <Button size="sm" onPress={() => onUseAsContext(node.id)}>{t("inspector.actions.useContext")}</Button> : null}
          {onRunTests && tests.length > 0 ? <Button size="sm" onPress={() => onRunTests(tests)}>{t("inspector.actions.runTests", { count: tests.length })}</Button> : null}
        </div>
        <p className="meta gi-note" role="status">{exportNote ? <><Icon name="check" size="s" /> {exportNote}</> : null}</p>
      </div>
    </aside>
  );
}
