import { isLibraryActionResult, type LibraryActionResult } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

/** Optional boundary until the main process advertises library_actions. Paths never enter this API. */
export interface LibraryActionsPort {
  pick: (conversation: string, kind: "extra" | "skill" | "plugin", signal: AbortSignal) => Promise<LibraryActionResult | null>;
  prepareRemoval: (conversation: string, action: "remove_extra" | "remove_skill" | "remove_plugin" | "enable_plugin" | "disable_plugin", itemId: string, signal: AbortSignal) => Promise<LibraryActionResult>;
  commit: (conversation: string, preview: LibraryActionResult, approved: boolean, confirmation: string, signal: AbortSignal) => Promise<LibraryActionResult>;
}

export function createLibraryActionsPort(): LibraryActionsPort | null {
  const bridge: unknown = getBridge();
  if (!bridge || typeof bridge !== "object" || !("requestView" in bridge) || typeof bridge.requestView !== "function"
    || !("pickLibraryPackage" in bridge) || typeof bridge.pickLibraryPackage !== "function") return null;
  const request = bridge.requestView;
  const picker = bridge.pickLibraryPackage;
  async function invoke(conversation: string, kind: string, args: Record<string, unknown>, signal: AbortSignal, pickKind?: "extra" | "skill" | "plugin") {
    const pickerCancel = new AbortController();
    const combined = AbortSignal.any([signal, pickerCancel.signal]);
    let cancelled = false;
    try {
      const response = await runRuntimeRequest(conversation, (id) => {
        if (pickKind) {
          void Promise.resolve(Reflect.apply(picker, bridge, [conversation, pickKind, id])).then((reply: unknown) => {
            if (reply === null) { cancelled = true; pickerCancel.abort(); }
          }).catch(() => pickerCancel.abort());
        } else Reflect.apply(request, bridge, [conversation, kind, id, args]);
      }, (event) => event.type === "library.action.result" ? event.result as unknown as Record<string, unknown> : undefined,
      { signal: combined, requestId: `desktop-view-library-${crypto.randomUUID()}`, timeoutMs: 120_000 });
      if (!isLibraryActionResult(response)) throw new Error("invalid-library-action");
      return response;
    } catch (error) {
      if (cancelled) return null;
      throw error;
    }
  }
  return {
    pick: (conversation, kind, signal) => invoke(conversation, "library.action.prepare", {}, signal, kind),
    prepareRemoval: async (conversation, action, itemId, signal) => {
      const result = await invoke(conversation, "library.action.prepare", { action, item_id: itemId }, signal);
      if (!result) throw new Error("cancelled");
      return result;
    },
    commit: async (conversation, preview, approved, confirmation, signal) => {
      const result = await invoke(conversation, "library.action.commit", { approval_id: preview.approval_id, confirmation_token: confirmation, approved }, signal);
      if (!result) throw new Error("cancelled");
      return result;
    },
  };
}
