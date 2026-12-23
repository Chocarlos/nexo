// Resumen de la mision en curso y arbol de ejecucion (Mision.dc.html). Solo pinta
// lo que trae el snapshot; las acciones (pausar, detener) aparecen solo si quien lo
// monta puede ejecutarlas de verdad.
import { memo, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { ActivityDots, Ic } from "../shell/Ic";
import {
  MISSION_PHASES,
  elapsedMinutes,
  isTerminal,
  isWorking,
  phaseProgress,
  phaseState,
  statusTone,
  type MissionSnapshot,
  type MissionStep,
  type MissionTreeNode,
  type StepState,
} from "./missionModel";
import "./mission.css";

export interface MissionSummaryProps {
  mission: MissionSnapshot;
  now?: number;
  /** Solo se pasa si quien monta puede detenerla de verdad (cancelar el turno vivo). */
  onPause?: () => void;
  onStop?: () => void;
  /** Si se pasa `onToggleCollapsed`, la tarjeta muestra el botón de plegar. */
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
}

export const MissionSummary = memo(function MissionSummary({ mission, now, onPause, onStop, collapsed = false, onToggleCollapsed }: MissionSummaryProps) {
  const { t } = useTranslation("mission");
  const minutes = elapsedMinutes(mission.startedAt, now);
  const progress = phaseProgress(mission.phase, mission.status);
  const tone = statusTone(mission.status);
  const meta = [
    minutes !== null ? t("minutes", { count: minutes }) : null,
    mission.stepLimit ? t("stepsOf", { done: mission.stepsDone, limit: mission.stepLimit }) : t("steps", { count: mission.stepsDone }),
    mission.autoApproveSafe === null ? null : mission.autoApproveSafe ? t("autoApproveSafe") : t("askBefore"),
  ].filter(Boolean).join(" · ");
  const phaseIndex = MISSION_PHASES.indexOf(mission.phase);
  const phaseCount = t("phaseCount", { current: Math.max(1, phaseIndex + 1), total: MISSION_PHASES.length });
  // Plegado y desplegado pintan el botón en sitios distintos y React lo vuelve a montar:
  // si el foco estaba en él, se devuelve al botón nuevo para no perderlo en <body>.
  const toggleRef = useRef<HTMLButtonElement>(null);
  const refocusToggle = useRef(false);
  useEffect(() => {
    if (!refocusToggle.current) return;
    refocusToggle.current = false;
    toggleRef.current?.focus();
  }, [collapsed]);
  const toggle = onToggleCollapsed ? (
    <button
      ref={toggleRef}
      type="button"
      className="btn sm ghost ms-toggle"
      aria-expanded={!collapsed}
      aria-label={collapsed ? t("expandSummary") : t("collapseSummary")}
      onClick={(event) => {
        refocusToggle.current = event.currentTarget === document.activeElement;
        onToggleCollapsed();
      }}
    >
      <Ic name="chevD" size="s" className={collapsed ? "ms-chev collapsed" : "ms-chev"} />
    </button>
  ) : null;

  if (collapsed) {
    return (
      <section className="ms-card ms-compact" aria-label={t("summary")}>
        <span className={`pill ${tone}`}>
          {isWorking(mission.status) ? <ActivityDots size={13} /> : null}
          {t(`status.${mission.status}`)}
        </span>
        <span className="ms-goal-line" title={mission.goal}>{mission.goal}</span>
        <span className="meta mono ms-compact-progress">{phaseCount}</span>
        {toggle}
      </section>
    );
  }

  return (
    <section className="ms-card" aria-label={t("summary")}>
      <div className="ms-head">
        <span className={`pill ${tone}`}>
          {isWorking(mission.status) ? <ActivityDots size={13} /> : null}
          {t(`status.${mission.status}`)}
        </span>
        <span className="meta">{meta}</span>
        <span className="grow" />
        {toggle}
        {onPause ? <button type="button" className="btn sm" onClick={onPause}><Ic name="hand" size="s" />{t("pause")}</button> : null}
        {onStop ? <button type="button" className="btn sm danger" onClick={onStop}>{t("stop")}</button> : null}
      </div>
      <p className="ms-goal">{mission.goal}</p>
      <ol className="ms-phases" aria-label={t("phasesLabel")}>
        {MISSION_PHASES.map((phase, index) => {
          const state = phaseState(phase, mission.phase, mission.status);
          return (
            <li key={phase} className={`ms-phase ${state}`} aria-current={state === "current" ? "step" : undefined}>
              <span className="ms-phase-t">{t(`phase.${phase}`)}</span>
              {index < MISSION_PHASES.length - 1 ? <span className="meta" aria-hidden="true">→</span> : null}
            </li>
          );
        })}
      </ol>
      <div className="ms-progress">
        <div className="ms-bar" role="progressbar" aria-label={t("progress")} aria-valuemin={0} aria-valuemax={MISSION_PHASES.length} aria-valuenow={Math.max(0, phaseIndex) + (mission.status === "completed" ? 1 : 0.5)}>
          <span className="ms-fill" style={{ transform: `scaleX(${progress})` }} />
        </div>
        <span className="meta mono">{phaseCount}</span>
      </div>
      {mission.blockedReason ? <p className="ms-blocked" role="note">{t("blockedReason", { reason: mission.blockedReason })}</p> : null}
      {mission.summary && isTerminal(mission.status) ? <p className="meta ms-final">{mission.summary}</p> : null}
      {mission.steps.length > 0 ? (
        <ol className="ms-steps">
          {mission.steps.map((step, index) => <StepRow key={index} step={step} />)}
        </ol>
      ) : null}
    </section>
  );
});

function StepMark({ state }: { state: StepState }) {
  const { t } = useTranslation("mission");
  if (state === "done") return <span className="ms-mark done" role="img" aria-label={t("step.done")}><Ic name="check" size="s" /></span>;
  if (state === "running") return <span className="ms-mark run" role="img" aria-label={t("step.running")}><ActivityDots size={13} /></span>;
  if (state === "failed") return <span className="ms-mark fail" role="img" aria-label={t("step.failed")}><Ic name="x" size="s" /></span>;
  return <span className="ms-mark todo" role="img" aria-label={t("step.pending")} />;
}

function StepRow({ step }: { step: MissionStep }) {
  return (
    <li className={`ms-step ${step.state}`}>
      <StepMark state={step.state} />
      <span className="ms-step-t">{step.title}</span>
      {step.detail ? <span className="meta mono">{step.detail}</span> : null}
    </li>
  );
}

export const ExecutionTree = memo(function ExecutionTree({ mission }: { mission: MissionSnapshot }) {
  const { t } = useTranslation("mission");
  return (
    <div className="ms-tree-wrap">
      <ul className="ms-tree" aria-label={t("tree")}>
        {mission.tree.map((node, index) => <TreeRow key={index} node={node} />)}
      </ul>
      <div className="ms-tree-foot">
        <p className="lbl">{t("approvalsTitle")}</p>
        <p className="ms-foot-row"><Ic name="shieldOk" style={{ color: "var(--ok)" }} /><span>{mission.approvals.autoApproved === null ? t("approvalsPending", { count: mission.approvals.pending }) : t("approvalsSummary", { auto: mission.approvals.autoApproved, pending: mission.approvals.pending })}</span></p>
        {mission.cloudSends === null ? null : <p className="ms-foot-row"><Ic name={mission.cloudSends > 0 ? "cloud" : "laptop"} style={{ color: "var(--tx3)" }} /><span>{mission.cloudSends > 0 ? t("cloudSends", { count: mission.cloudSends }) : t("allLocal")}</span></p>}
      </div>
    </div>
  );
});

function TreeRow({ node }: { node: MissionTreeNode }) {
  return (
    <li className={`ms-node ${node.state}`} style={{ paddingLeft: 8 + node.depth * 18 }}>
      <StepMark state={node.state} />
      <span className="ttl">{node.title}</span>
      {node.detail ? <span className="meta mono">{node.detail}</span> : null}
    </li>
  );
}
