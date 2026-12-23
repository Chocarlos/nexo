import { isMissionCatalog, isMissionReport, type MissionCatalog, type MissionReport } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

export const MISSION_PAGE = 20;

/** Una pagina `mission.list` correlada; el catalogo abarca todas las conversaciones conocidas. */
export async function requestMissionCatalog(conversationId: string, offset = 0, signal?: AbortSignal): Promise<MissionCatalog> {
  const bridge = getBridge();
  if (!bridge?.requestView) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestView!(conversationId, "mission.list", id, { offset, limit: MISSION_PAGE }); },
    (event) => event.type === "mission.catalog" ? { catalog: event.catalog } : undefined,
    { signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isMissionCatalog(result.catalog)) throw new Error("invalid-catalog");
  return result.catalog;
}

/** Informe redactado de una mision; se pide con la conversacion duena de la mision. */
export async function requestMissionReport(conversationId: string, missionId: string, signal?: AbortSignal): Promise<MissionReport> {
  const bridge = getBridge();
  if (!bridge?.requestView) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestView!(conversationId, "mission.report.get", id, { mission_id: missionId }); },
    (event) => event.type === "mission.report" ? { report: event.report } : undefined,
    { signal, requestId: `desktop-view-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isMissionReport(result.report)) throw new Error("invalid-report");
  return result.report;
}

/** Descarga local del Markdown recibido; no toca el sistema de archivos desde el renderer. */
export function saveMissionReport(report: MissionReport): void {
  const url = URL.createObjectURL(new Blob([report.content], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = report.filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export async function cancelMission(conversationId: string, missionId: string, signal?: AbortSignal): Promise<void> {
  const bridge = getBridge(); if (!bridge?.requestView) throw new Error("unavailable");
  await runRuntimeRequest(conversationId, (id) => { bridge.requestView!(conversationId, "mission.cancel", id, { mission_id: missionId }); },
    (event) => event.type === "mission.cancel.result" && event.mission_id === missionId ? { status: event.status } : undefined, { signal, timeoutMs: 30_000 });
}

export async function resumeMission(conversationId: string, missionId: string, signal?: AbortSignal): Promise<void> {
  const bridge = getBridge(); if (!bridge?.requestView) throw new Error("unavailable");
  await runRuntimeRequest(conversationId, (id) => { bridge.requestView!(conversationId, "mission.resume", id, { mission_id: missionId }); },
    (event) => event.type === "mission.resume.result" && event.mission_id === missionId ? { status: event.status } : undefined, { signal, timeoutMs: 30_000 });
}
