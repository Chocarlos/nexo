import { composerScope, useComposerBus } from "../components/composerBus";
import { runRuntimeTool } from "../runtimeTool";
import { useNexoStore, type ActiveFile } from "../store";
import { useUiStore } from "../uiStore";

export function currentGraphScope(): string | null {
  const state = useNexoStore.getState();
  if (state.sidecarState !== "ready" || !state.activeConversationId || (state.capabilities?.features as Record<string, unknown> | undefined)?.code_graph !== 1) return null;
  const summary = state.conversationsById[state.activeConversationId]?.summary;
  return composerScope(state.activeConversationId, summary?.primary_working_directory, summary?.project_id);
}

export function graphFilePath(value: string): string {
  const path = value.replace(/\\/g, "/");
  if (!path || path.startsWith("/") || path.includes(":") || /[\x00-\x1f]/.test(path) || path.split("/").includes("..")) throw new Error("invalid-path");
  return path;
}

function assertOwner(scope: string, signal: AbortSignal) {
  if (signal.aborted || currentGraphScope() !== scope) throw new Error("cancelled");
}

async function readFile(id: string, scope: string, path: string, signal: AbortSignal, maxChars: number): Promise<ActiveFile> {
  if (useNexoStore.getState().activeConversationId !== id) throw new Error("cancelled");
  assertOwner(scope, signal);
  const result = await runRuntimeTool(id, "read_file", { path: graphFilePath(path), max_chars: maxChars, workspace_only: true }, {
    signal, requestId: `desktop-graph-${crypto.randomUUID()}`,
  });
  assertOwner(scope, signal);
  if (result.requires_approval === true) throw new Error("awaiting-approval");
  const artifacts = result.artifacts as Record<string, unknown> | undefined;
  if (result.status !== "ok" || typeof result.output !== "string" || !artifacts || typeof artifacts.path !== "string") throw new Error("read-failed");
  const preview = result.output.slice(0, maxChars);
  return { path: graphFilePath(artifacts.path), content: preview, originalContent: preview, saving: false,
    editable: artifacts.extractor === "text" && artifacts.degraded !== true && result.output.length < maxChars,
    extractor: typeof artifacts.extractor === "string" ? artifacts.extractor : "unknown" };
}

export async function openGraphFile(id: string, scope: string, path: string, signal: AbortSignal): Promise<void> {
  const file = await readFile(id, scope, path, signal, 200_000);
  assertOwner(scope, signal);
  const conversation = useNexoStore.getState().conversationsById[id];
  if (!conversation) throw new Error("cancelled");
  if (conversation.activeFile && (conversation.activeFile.content !== conversation.activeFile.originalContent || conversation.activeFile.saving || conversation.activeFile.saveApproval)) throw new Error("unsaved-file");
  useNexoStore.setState((state) => ({ activeFile: file, conversationsById: { ...state.conversationsById, [id]: {
    ...state.conversationsById[id], activeFile: file, fileOpen: null, fileOpenError: null,
    authorizedPaths: [...new Set([...state.conversationsById[id].authorizedPaths, file.path])],
  } } }));
  assertOwner(scope, signal);
  useUiStore.getState().navigate("conversation");
  useUiStore.getState().setPanelTab("files");
  useUiStore.getState().togglePanel(true);
}

export async function insertGraphContext(id: string, scope: string, path: string, signal: AbortSignal, heading: (path: string) => string): Promise<void> {
  const file = await readFile(id, scope, path, signal, 16_000);
  assertOwner(scope, signal);
  const runs = file.content.match(/`+/g) ?? [];
  const fence = "`".repeat(Math.max(3, ...runs.map((run) => run.length + 1)));
  useComposerBus.getState().insert(`${heading(file.path)}\n${fence}\n${file.content}\n${fence}`, scope);
  useUiStore.getState().navigate("conversation");
}

export async function runGraphTests(id: string, scope: string, paths: readonly string[], signal: AbortSignal): Promise<"completed" | "failed" | "blocked" | "cancelled" | "unverified" | "awaiting-approval"> {
  if (useNexoStore.getState().activeConversationId !== id) throw new Error("cancelled");
  assertOwner(scope, signal);
  if (!paths.length || paths.length > 20) throw new Error("invalid-tests");
  const selected = [...new Set(paths.map(graphFilePath))];
  const result = await runRuntimeTool(id, "run_tests", { paths: selected }, { signal, timeoutMs: 180_000, requestId: `desktop-graph-${crypto.randomUUID()}` });
  assertOwner(scope, signal);
  if (result.requires_approval === true) return "awaiting-approval";
  const artifacts = result.artifacts as Record<string, unknown> | undefined;
  if (result.status === "blocked") return "blocked";
  if (result.status === "cancelled" || artifacts?.status === "cancelled") return "cancelled";
  if (result.status === "ok" && artifacts?.returncode === 0 && artifacts.skipped !== true) return "completed";
  if (typeof artifacts?.returncode === "number" && Number.isInteger(artifacts.returncode) && artifacts.returncode !== 0) return "failed";
  return "unverified";
}
