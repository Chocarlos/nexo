import { isReviewSnapshot, isReviewWorktreeRemoval, type ReviewSnapshot, type ReviewWorktreeRemoval } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

/** Una peticion `review.get` correlada; rechaza respuestas que no cumplen el contrato. */
export async function requestReview(conversationId: string, signal?: AbortSignal): Promise<ReviewSnapshot> {
  const bridge = getBridge();
  if (!bridge?.requestReview) throw new Error("unavailable");
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestReview!(conversationId, "review.get", {}, id); },
    (event) => event.type === "review.snapshot" ? { review: event.review } : undefined,
    { signal, requestId: `desktop-review-${globalThis.crypto.randomUUID()}`, timeoutMs: 30_000 },
  );
  if (!isReviewSnapshot(result.review)) throw new Error("invalid-review");
  return result.review;
}

/**
 * Borrado gobernado de un worktree gestionado. Sin `approval` pide el plan y el grant de un solo
 * uso; con él (y el token que escribió la persona) ejecuta. El runtime decide; aquí solo se valida.
 */
export async function removeWorktree(conversationId: string, target: string, approval?: { id: string; token: string }, signal?: AbortSignal): Promise<ReviewWorktreeRemoval> {
  const bridge = getBridge();
  if (!bridge?.requestReview) throw new Error("unavailable");
  const args = approval ? { target, approval_id: approval.id, confirmation_token: approval.token } : { target };
  const result = await runRuntimeRequest(conversationId,
    (id) => { bridge.requestReview!(conversationId, "review.worktree.remove", args, id); },
    (event) => event.type === "review.worktree.result" ? { result: event.result } : undefined,
    { signal, requestId: `desktop-review-${globalThis.crypto.randomUUID()}`, timeoutMs: 60_000 },
  );
  const removal = result.result;
  if (!isReviewWorktreeRemoval(removal) || removal.target !== target || (approval ? removal.status === "approval_required" : removal.status !== "approval_required")) throw new Error("invalid-review");
  return removal;
}
