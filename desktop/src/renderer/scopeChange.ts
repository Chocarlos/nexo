import { create } from "zustand";
import { getBridge } from "./bridge";
import { runRuntimeRequest } from "./runtimeTool";

type ScopeTool = "add_working_directory" | "open_as_project";
interface ScopeChange {
  conversationId: string;
  path: string;
  tool: ScopeTool;
  phase: "confirm" | "running" | "error";
}
export const useScopeChange = create<{ change: ScopeChange | null }>(() => ({ change: null }));

/** Keep the chosen path and owner together, including across conversation switches. */
export function requestScopeChange(conversationId: string, path: string, tool: ScopeTool): void {
  if (useScopeChange.getState().change) return;
  useScopeChange.setState({ change: { conversationId, path, tool, phase: "confirm" } });
}

export function dismissScopeChange(): void {
  if (useScopeChange.getState().change?.phase !== "running") useScopeChange.setState({ change: null });
}

/** The human confirms first; the backend still issues and consumes its exact single-use grant. */
export async function confirmScopeChange(): Promise<void> {
  const change = useScopeChange.getState().change;
  const bridge = getBridge();
  if (!change || change.phase !== "confirm" || !bridge) return;
  useScopeChange.setState({ change: { ...change, phase: "running" } });
  let operation: string | undefined;
  let granted = false;
  const send = (approvalId?: string, token?: string) => runRuntimeRequest(change.conversationId,
    (id) => { bridge.runTool(change.conversationId, change.tool, { path: change.path }, approvalId, token, operation, id); },
    (event) => {
      if (event.type !== "tool.result" || event.name !== change.tool) return undefined;
      if (event.result.requires_approval === true && event.turn_id) operation = event.turn_id;
      return { ...event.result, operation: event.turn_id };
    },
    { timeoutMs: 30_000, waitForApprovalRelease: true });
  try {
    let result = await send();
    if (result.requires_approval === true) {
      operation = typeof result.operation === "string" ? result.operation : undefined;
      if (!operation || typeof result.approval_id !== "string" || result.confirm_strict === true) throw new Error("invalid-approval");
      result = await send(result.approval_id, typeof result.confirmation_token === "string" ? result.confirmation_token : undefined);
    }
    if (result.status !== "ok" || result.requires_approval === true) throw new Error("scope-change-failed");
    granted = true;
    useScopeChange.setState({ change: null });
  } catch {
    useScopeChange.setState({ change: { ...change, phase: "error" } });
  } finally {
    // A failed/expired grant must never strand this conversation awaiting a hidden decision.
    if (operation && !granted) bridge.cancel(change.conversationId, operation);
  }
}
