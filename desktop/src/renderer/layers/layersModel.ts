// Modelo puro de la pestaña Capas. Solo asigna a una capa lo que el runtime DEMUESTRA con
// eventos del bridge 0.5: los `phase` de un turno (stage emitido por nexo/response_cycle_flow.py
// y nexo/pipeline_flow.py) y la aprobacion pendiente. El resto de capas queda vacia hasta que
// exista un evento de snapshot por capa (LayersSnapshot).
import type { PhaseInfo } from "../store";
import type { TurnLayerCode, UiApprovalEvent } from "../../shared/protocol";

export const LAYER_IDS = ["turn", "context", "model", "prepass", "security", "changes", "validation", "memory", "evidence"] as const;
export type LayerId = typeof LAYER_IDS[number];

export interface LayerSnapshotEntry {
  id: LayerId;
  /** Resumen respaldado por el runtime para esta capa. */
  summary: string;
  /** Texto fijo del bridge como codigo estable: el panel lo traduce y `summary` queda de respaldo. */
  code?: TurnLayerCode;
  count?: number;
  facts?: readonly string[];
}

/** Contrato previsto para el futuro evento de snapshot de capas del turno. */
export interface LayersSnapshot {
  conversationId: string;
  turnId: string;
  layers: readonly LayerSnapshotEntry[];
}

export interface LayerView {
  id: LayerId;
  phases: readonly PhaseInfo[];
  approval: UiApprovalEvent | null;
  snapshot: LayerSnapshotEntry | null;
}

// Stages reales que llegan como evento `phase` (ProgressUpdate del ciclo de respuesta):
// - interpret / plan: clasificacion de la tarea y plan del pipeline (ciclo del turno).
// - gather: lectura de archivos (recuperacion de contexto).
// - model: generacion con el modelo.
// - validate / revise / adversarial: validacion y auto-revision.
// - problem_map / hypothesis: ledger de evidencia XHIGH.
// `pdf`/`office` NO son fases del turno (son progreso de extraccion de adjuntos) y no se mapean.
const STAGE_LAYER: Readonly<Record<string, LayerId>> = {
  interpret: "turn",
  plan: "turn",
  gather: "context",
  model: "model",
  validate: "validation",
  revise: "validation",
  adversarial: "validation",
  problem_map: "evidence",
  hypothesis: "evidence",
};

export function layerForStage(stage: string): LayerId | null {
  return Object.prototype.hasOwnProperty.call(STAGE_LAYER, stage) ? STAGE_LAYER[stage] : null;
}

/** Capas que muestran una aprobacion pendiente: seguridad siempre; un parche ademas es un cambio propuesto. */
function approvalFor(id: LayerId, approval: UiApprovalEvent | null): UiApprovalEvent | null {
  if (!approval) return null;
  if (id === "security") return approval;
  if (id === "changes" && approval.kind === "patch") return approval;
  return null;
}

export function buildLayerViews(phases: readonly PhaseInfo[], approval: UiApprovalEvent | null, snapshot?: LayersSnapshot): LayerView[] {
  return LAYER_IDS.map((id) => ({
    id,
    phases: phases.filter((phase) => layerForStage(phase.stage) === id),
    approval: approvalFor(id, approval),
    snapshot: snapshot?.layers.find((layer) => layer.id === id) ?? null,
  }));
}
