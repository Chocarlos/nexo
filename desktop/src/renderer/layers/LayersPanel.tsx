// Pestaña Capas del turno (CapasTurno.dc.html / Conversacion.dc.html 343-364).
// Pinta fases, aprobacion y turn.details negociado del bridge 0.7.
// Las capas sin evidencia dicen
// «Sin datos de esta capa». Sin datos de demostracion: solo lo que llega del bridge.
import { useTranslation } from "react-i18next";
import { Icon, type IconName } from "../ui";
import { useNexoStore } from "../store";
import { buildLayerViews, type LayerId, type LayersSnapshot } from "./layersModel";
import { startPhaseTrail, useLayerTrails } from "./phaseTrail";
import "./layers.css";
import { TurnRouting } from "./TurnRouting";

startPhaseTrail();

const LAYER_ICONS: Record<LayerId, IconName> = {
  turn: "route", context: "search", model: "cpu", prepass: "plan", security: "shield",
  changes: "diff", validation: "check", memory: "brain", evidence: "file",
};

const NO_PHASES: never[] = [];

export interface LayersPanelProps {
  conversationId: string;
  /** Override de presentacion; produccion usa turn.details del store. */
  snapshot?: LayersSnapshot;
}

export function LayersPanel({ conversationId, snapshot }: LayersPanelProps) {
  const { t } = useTranslation("layers");
  const trail = useLayerTrails((state) => state.trails[conversationId]);
  const approval = useNexoStore((state) => state.conversationsById[conversationId]?.pendingApproval ?? null);
  const details = useNexoStore((state) => state.conversationsById[conversationId]?.latestTurnDetails);
  const liveSnapshot = details ? { conversationId, turnId: details.turn_id, layers: details.details.layers } : undefined;
  const views = buildLayerViews(trail?.phases ?? NO_PHASES, approval, snapshot?.conversationId === conversationId ? snapshot : liveSnapshot);

  return (
    <section className="ly-panel" tabIndex={0} aria-labelledby="ly-title">
      <header className="ly-header">
        <h3 id="ly-title">{t("title")}</h3>
        <p className="meta">{trail || details ? t("subtitle") : t("noTurn")}</p>
      </header>
      <TurnRouting conversationId={conversationId} />
      <ol className="layers">
        {views.map(({ id, phases, approval: layerApproval, snapshot: layerSnapshot }) => {
          const hasData = !!layerSnapshot || phases.length > 0 || !!layerApproval;
          const stages = [...new Set(phases.map((phase) => phase.stage))];
          return (
            <li className={`ly${hasData ? " has-data" : ""}`} key={id}>
              <span className="li" aria-hidden="true"><Icon name={LAYER_ICONS[id]} size="s" /></span>
              <div className="ly-body">
                <p className="ly-title">{t(`layer.${id}`)}</p>
                {layerSnapshot ? <p className="ly-summary">{layerSnapshot.code ? t(`summaryCode.${layerSnapshot.code}`, { count: layerSnapshot.count ?? 0, defaultValue: layerSnapshot.summary }) : layerSnapshot.summary}</p> : null}
                {phases.map((phase, index) => (
                  <p className="ly-summary" key={`${phase.stage}-${phase.iteration}-${index}`}>
                    {phase.message || t("phaseSeen", { stage: phase.stage })}
                  </p>
                ))}
                {layerApproval ? (
                  <p className="ly-summary">
                    {id === "changes"
                      ? t("patchPending", { count: layerApproval.files?.length ?? 0 })
                      : t("approvalPending", { kind: t(`approvalKind.${layerApproval.kind}`) })}
                  </p>
                ) : null}
                {!hasData ? <p className="ly-empty">{t("emptyLayer")}</p> : null}
                {(layerSnapshot?.facts?.length || stages.length) ? (
                  <ul className="facts" aria-label={t("factsLabel")}>
                    {layerSnapshot?.facts?.map((fact, index) => <li key={`fact-${index}`}>{fact}</li>)}
                    {stages.map((stage) => <li key={`stage-${stage}`} className="mono">{stage}</li>)}
                  </ul>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
