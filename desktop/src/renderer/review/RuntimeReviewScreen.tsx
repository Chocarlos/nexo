import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ReviewRestorePoint, ReviewSnapshot, ReviewWorktree, ReviewWorktreeRemoval, TurnDetailsEvent } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { TurnChanges } from "../diff/TurnChanges";
import { useNexoStore } from "../store";
import { ConfirmDialog } from "../ui";
import { useUiStore } from "../uiStore";
import { ReviewScreen, type ReviewUnavailable } from "./ReviewScreen";
import { removeWorktree, requestReview } from "./reviewRuntime";

/** `TurnChanges` solo necesita patch, diff y rutas: el resto del detalle del turno no aplica aquí. */
function pointDetails(conversationId: string, point: ReviewRestorePoint): TurnDetailsEvent {
  return {
    type: "turn.details", conversation_id: conversationId, turn_id: point.turn_id,
    details: {
      mission_mode: null, context_paths: [], risk_class: point.risk_class, risk_reason: null, patch_id: point.patch_id,
      changed_paths: point.changed_paths, rollback_available: point.rollback_available, diff: point.diff, layers: [],
    },
  };
}

function failureText(failure: unknown, t: (key: string) => string): string {
  const message = failure instanceof Error ? failure.message : String(failure);
  return ["disconnected", "busy", "timeout", "invalid-review", "unavailable"].includes(message) ? t(`failure.${message}`) : message;
}

/** Composición de producción: pide `review.get` para la conversación activa, restaura vía `restore_patch`
 * y borra worktrees gestionados con el grant de un solo uso y el token escrito que exige el runtime. */
export function RuntimeReviewScreen() {
  const { t } = useTranslation("review");
  const id = useNexoStore((state) => state.activeConversationId);
  const focus = useUiStore((state) => state.reviewFocus);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const supported = useNexoStore((state) => (state.capabilities?.features as Record<string, unknown> | undefined)?.review === 1);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const owner = JSON.stringify([id, root]);
  const unavailable: ReviewUnavailable | null = !ready ? "disconnected" : !id ? "no-conversation" : !supported ? "unsupported" : null;
  const [received, setReceived] = useState<{ owner: string; review: ReviewSnapshot } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pendingRemoval, setPendingRemoval] = useState<{ owner: string; plan: ReviewWorktreeRemoval } | null>(null);
  const current = useRef<AbortController | null>(null);

  const load = useCallback((): void => {
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    setError(null);
    if (unavailable || !id) { setLoading(false); return; }
    setLoading(true);
    void requestReview(id, controller.signal)
      .then((review) => { if (!controller.signal.aborted) setReceived({ owner, review }); })
      .catch((failure: unknown) => { if (!controller.signal.aborted) setError(failureText(failure, t)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [id, owner, unavailable, t]);

  useEffect(() => { load(); return () => current.current?.abort(); }, [load]);
  useEffect(() => { setNotice(null); setPendingRemoval(null); }, [owner]);

  // Un restore terminado (o un turno con parche nuevo) cambia git y los puntos: se vuelve a pedir.
  useEffect(() => {
    if (!id) return undefined;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const off = getBridge()?.onEvent((event) => {
      if (!("conversation_id" in event) || event.conversation_id !== id) return;
      const restored = event.type === "tool.result" && event.name === "restore_patch" && event.result.status === "ok";
      if (!restored && event.type !== "turn.details") return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(load, 250);
    });
    return () => { off?.(); if (timer) clearTimeout(timer); };
  }, [id, load]);

  const askRemoval = (row: ReviewWorktree): void => {
    if (!id) return;
    setNotice(null); setError(null);
    const requestedFor = owner;
    void removeWorktree(id, row.path)
      .then((plan) => { if (requestedFor === owner) setPendingRemoval({ owner: requestedFor, plan }); })
      .catch((failure: unknown) => setError(failureText(failure, t)));
  };
  const confirmRemoval = (typed?: string): void => {
    const pending = pendingRemoval;
    setPendingRemoval(null);
    if (!id || !pending || pending.owner !== owner || !pending.plan.approval_id || !typed) return;
    setLoading(true);
    void removeWorktree(id, pending.plan.target, { id: pending.plan.approval_id, token: typed })
      .then((result) => {
        setNotice(result.status === "removed" ? t("removed", { name: result.name }) : t("removeFailed", { name: result.name, detail: result.stderr || String(result.returncode) }));
      })
      .catch((failure: unknown) => setError(failureText(failure, t)))
      .finally(load);
  };

  const review = !unavailable && received?.owner === owner ? received.review : null;
  const plan = pendingRemoval?.owner === owner ? pendingRemoval.plan : null;
  const focusedPatchId = focus?.conversationId === id ? focus.patchId : null;
  return (
    <>
      <ReviewScreen key={JSON.stringify([owner, focusedPatchId])} focusedPatchId={focusedPatchId}
        review={review} unavailable={unavailable} loading={loading} error={error} notice={notice} onRefresh={load}
        onRemoveWorktree={askRemoval}
        renderRestore={id ? (point) => <TurnChanges conversationId={id} details={pointDetails(id, point)} title={t("diffTitle")} /> : undefined} />
      <ConfirmDialog open={plan !== null} onOpenChange={(open) => { if (!open) setPendingRemoval(null); }}
        title={t("removeTitle")} confirmLabel={t("removeConfirm")} cancelLabel={t("cancel")} danger
        confirmText={plan?.confirmation_token ?? undefined} onConfirm={confirmRemoval}>
        <p>{t("removeBody")}</p>
        <p className="mono">{plan?.command}</p>
      </ConfirmDialog>
    </>
  );
}
