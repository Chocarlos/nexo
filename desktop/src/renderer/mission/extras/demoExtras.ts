// Datos de DEMOSTRACION para __mock.tsx. La pantalla real nunca importa este archivo.
import type { BackgroundProcessesSnapshot, MissionReportSnapshot, PatchHistorySnapshot, SubagentsSnapshot } from "./extrasModel";

export const demoSubagents: SubagentsSnapshot = {
  jobId: "demo-job",
  runs: [
    { role: "explorer", state: "done", summary: "Mapa de módulos afectados", proposedPatch: false },
    { role: "builder", state: "running", proposedPatch: true },
    { role: "reviewer", state: "pending", proposedPatch: false },
  ],
};

export const demoReport: MissionReportSnapshot = {
  jobId: "demo-job",
  generatedAt: "2026-10-07 11:30",
  files: ["report.md", "report.json", "safe_diff.patch", "timeline.jsonl"],
};

export const demoProcesses: BackgroundProcessesSnapshot = {
  processes: [
    { id: "p1", command: "npm run dev", state: "running" },
    { id: "p2", command: "git fetch", state: "exited", exitCode: 0 },
  ],
};

export const demoPatches: PatchHistorySnapshot = {
  patches: [
    { patchId: "patch-0001", appliedAt: "2026-10-07 10:12", fileCount: 3, validation: "passed", rolledBack: false },
    { patchId: "patch-0002", appliedAt: "2026-10-07 10:40", fileCount: 1, validation: "failed", rolledBack: true },
  ],
};
