import { useEffect, useRef, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import type { TurnDetailsEvent } from "../../shared/protocol";
import { getBridge } from "../bridge";
import type { PatchProposal } from "../store";
import { ConfirmDialog } from "../ui";
import { ChangesPanel } from "./ChangesPanel";
import { hunkFingerprint } from "./unifiedDiff";

/** Texto es/en del resultado del restore: el bridge manda status y codigo, nunca texto para mostrar. */
function restoreStatusText(result: Record<string, unknown>, t: TFunction<"diff">): string {
  if (result.status === "ok") return t("revert.done");
  const code = typeof result.blocked_reason === "string" ? result.blocked_reason : "";
  if (code && i18nHasReason(code, t)) return t(`revert.reason.${code}`);
  return code ? t("revert.failedWithCode", { code }) : t("revert.failed");
}

function i18nHasReason(code: string, t: TFunction<"diff">): boolean {
  return /^[a-z_]+$/u.test(code) && t(`revert.reason.${code}`, { defaultValue: "" }) !== "";
}

interface Approval { id: string; operation: string; token?: string }

/** Restaura el snapshot observado; conserva la identidad server-owned de su gate. */
export function TurnChanges({ conversationId, details, proposal, title }: {
  conversationId: string; details?: TurnDetailsEvent; proposal?: PatchProposal | null; title: string;
}) {
  const { t } = useTranslation("diff");
  const [approval, setApproval] = useState<Approval | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [restored, setRestored] = useState(false);
  const [partialConfirm, setPartialConfirm] = useState(false);
  const [partialKind, setPartialKind] = useState<"file" | "hunk">("file");
  const scopeArgs = useRef<Record<string, unknown>>({});
  const selectedPatch = useRef<string | null>(null);
  const requestId = useRef<string | null>(null);
  const approvalRef = useRef<Approval | null>(null);
  const applied = details?.details;
  useEffect(() => {
    setRestored(false);
    setStatus(null);
  }, [details?.turn_id, details?.details.diff]);
  useEffect(() => getBridge()?.onEvent?.((event) => {
    if (!("conversation_id" in event) || event.conversation_id !== conversationId || !("id" in event) || event.id !== requestId.current) return;
    if (event.type === "busy" || event.type === "error") {
      setWaiting(false);
      setStatus(event.type === "error" ? t("revert.failed") : t("revert.busy"));
    }
    if (event.type !== "tool.result" || event.name !== "restore_patch") return;
    setWaiting(false);
    if (event.result.requires_approval === true) {
      const id = event.result.approval_id;
      const token = event.result.confirmation_token;
      if (typeof id !== "string" || !event.turn_id || (event.result.confirm_strict === true && typeof token !== "string")) {
        setStatus(t("revert.invalidApproval"));
        return;
      }
      const pending = { id, operation: event.turn_id, ...(event.result.confirm_strict === true ? { token: token as string } : {}) };
      approvalRef.current = pending;
      setApproval(pending);
    } else {
      setApproval(null);
      approvalRef.current = null;
      setRestored(event.result.status === "ok");
      setStatus(restoreStatusText(event.result, t));
    }
  }), [conversationId, t]);
  const send = (typedToken?: string): void => {
    const bridge = getBridge();
    if (!bridge || !(selectedPatch.current ?? applied?.patch_id)) throw new Error(t("revert.notConnected"));
    requestId.current = `restore-${crypto.randomUUID()}`;
    setWaiting(true);
    bridge.runTool(conversationId, "restore_patch", { patch_id: selectedPatch.current ?? applied?.patch_id, ...scopeArgs.current }, approval?.id, typedToken, approval?.operation, requestId.current);
  };
  const cancelApproval = (): void => {
    if (approvalRef.current) getBridge()?.cancel(conversationId, approvalRef.current.operation);
    approvalRef.current = null;
    setApproval(null);
  };
  useEffect(() => () => {
    if (approvalRef.current) getBridge()?.cancel(conversationId, approvalRef.current.operation);
  }, [conversationId]);
  const canRestore = applied?.rollback_available && applied.patch_id && !waiting && !restored && !approval;
  // Sin boton no siempre significa que el runtime no revierta: se dice el motivo real de este momento.
  const revertNote = canRestore ? undefined
    : waiting ? t("revert.working")
    : approval ? t("revert.awaitingApproval")
    : restored ? t("revert.alreadyReverted")
    : applied?.patch_id ? t("revert.noBackup")
    : proposal ? t("revert.proposalOnly")
    : ""; // sin cambios aplicados ni propuesta no hay nada que revertir y no se afirma nada
  return <>
    <ChangesPanel hideTitle title={title} diffText={applied?.patch_id ? applied.diff : proposal?.diff ?? null}
      files={applied?.changed_paths.length ? applied.changed_paths : proposal?.files}
      proposal={applied?.patch_id ? undefined : proposal?.decision}
      onRevertTurn={canRestore ? () => { selectedPatch.current = applied.patch_id; scopeArgs.current = {}; send(); } : undefined}
      revertNote={revertNote}
      onRevertFile={canRestore ? (file) => { selectedPatch.current = applied.patch_id; scopeArgs.current = { path: file.path }; setPartialKind("file"); setPartialConfirm(true); } : undefined}
      onRevertHunk={canRestore ? (file, hunk, index) => { if (file.malformed || hunk.malformed) return; selectedPatch.current = applied.patch_id; scopeArgs.current = { path: file.path, hunk_index: index, hunk_fingerprint: hunkFingerprint(hunk) }; setPartialKind("hunk"); setPartialConfirm(true); } : undefined} />
    <ConfirmDialog open={partialConfirm} onOpenChange={setPartialConfirm} title={t(`revert.${partialKind}Title`)}
      confirmLabel={t("revert.partialConfirm")} danger onConfirm={() => { send(); setPartialConfirm(false); }}>
      <p>{t("revert.runtimeApproval")}</p><p>{String(scopeArgs.current.path ?? "")}</p>
    </ConfirmDialog>
    {status ? <p role="status">{status}</p> : null}
    {waiting ? <p role="status">{t("revert.working")}</p> : null}
    <ConfirmDialog open={approval !== null} onOpenChange={(open) => { if (!open) cancelApproval(); }}
      title={scopeArgs.current.path ? t(`revert.${partialKind}Title`) : t("revert.title")} confirmLabel={t(scopeArgs.current.path ? "revert.partialConfirm" : "revert.confirm")} danger confirmText={approval?.token}
      onConfirm={(typed) => { send(typed); approvalRef.current = null; setApproval(null); }}>
      <p>{t("revert.runtimeApproval")}</p>
      <ul>{(scopeArgs.current.path ? [String(scopeArgs.current.path)] : applied?.changed_paths)?.map((path) => <li key={path}>{path}</li>)}</ul>
    </ConfirmDialog>
  </>;
}
