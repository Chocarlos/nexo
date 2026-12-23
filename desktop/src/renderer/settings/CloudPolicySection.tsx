import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ProjectCloudPolicy, SettingsConfirmation } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { Button, ConfirmDialog } from "../ui";
import { requestCloudPolicy } from "./cloudPolicyRuntime";

type View = { owner: string; policy: ProjectCloudPolicy | null; pending: boolean; error: "busy" | "failed" | null };

export function CloudPolicySection() {
  const { t } = useTranslation("execution");
  const id = useNexoStore((s) => s.activeConversationId);
  const scope = useNexoStore((s) => id ? s.conversationsById[id]?.summary : undefined);
  const enabled = useNexoStore((s) => s.sidecarState === "ready" && (s.capabilities?.features as Record<string, unknown> | undefined)?.project_cloud_policy === 1);
  const busy = useNexoStore((s) => s.turnInFlight || s.sendPending);
  const owner = JSON.stringify([id, scope?.project_id, scope?.primary_working_directory, enabled]);
  const currentOwner = useRef(owner); currentOwner.current = owner;
  const active = useRef<AbortController | null>(null);
  const [state, setState] = useState<View>({ owner, policy: null, pending: false, error: null });
  const [review, setReview] = useState<{ owner: string; args: Record<string, unknown>; confirmation: SettingsConfirmation } | null>(null);
  const view = state.owner === owner ? state : { owner, policy: null, pending: Boolean(id && enabled), error: null };

  const run = useCallback((kind: "cloud.policy.get" | "cloud.policy.set", args: Record<string, unknown> = {}) => {
    if (!id || active.current || currentOwner.current !== owner) return;
    const controller = new AbortController(); active.current = controller;
    setState((old) => ({ owner, policy: old.owner === owner ? old.policy : null, pending: true, error: null }));
    requestCloudPolicy(id, kind, args, controller.signal)
      .then(({ confirmation, ...policy }) => {
        if (controller.signal.aborted || currentOwner.current !== owner) return;
        if (confirmation) setReview({ owner, args, confirmation });
        setState({ owner, policy, pending: false, error: null });
      })
      .catch((error: unknown) => { if (!controller.signal.aborted && currentOwner.current === owner) setState((old) => ({ ...old, owner, pending: false, error: error instanceof Error && error.message === "busy" ? "busy" : "failed" })); })
      .finally(() => { if (active.current === controller) active.current = null; });
  }, [id, owner]);

  useEffect(() => {
    active.current?.abort(); active.current = null;
    setReview(null); setState({ owner, policy: null, pending: false, error: null });
    if (enabled && id) run("cloud.policy.get", scope?.project_id ? { project_id: scope.project_id } : {});
    return () => { active.current?.abort(); active.current = null; };
  }, [owner, enabled, id, run, scope?.project_id]);

  const p = view.policy;
  const projectLabel = scope?.primary_working_directory ?? p?.project_id ?? t("cloudPolicy.noProject");
  const prepare = (allow: boolean) => {
    if (currentOwner.current !== owner || !p?.project_id || view.pending || busy || !enabled) return;
    run("cloud.policy.set", { enabled: allow, consent_version: p.current_consent_version, project_id: p.project_id, prepare: true });
  };
  return <section className="settings-sec" aria-labelledby="project-cloud-title">
    <div className="card">
      <div className="set"><div className="txt"><b id="project-cloud-title">{t("cloudPolicy.title")}</b><span>{t("cloudPolicy.hint")}</span></div></div>
      <p className="meta">{t("settings:cloud.body")}</p>
      {!id ? <p className="meta">{t("cloudPolicy.noConversation")}</p>
        : !enabled ? <p className="meta">{t("cloudPolicy.unavailable")}</p>
          : p ? <>
            <p className="meta">{t("cloudPolicy.project", { project: projectLabel })}</p>
            <p role="status">{t(`cloudPolicy.${!p.available ? "noProject" : p.requires_reconsent ? "obsolete" : p.inherits_global ? "inherited" : p.enabled ? "allowed" : "denied"}`)}</p>
            {p.available ? <div className="set">
              <Button isDisabled={view.pending || busy} onPress={() => prepare(true)}>{t(p.enabled && !p.requires_reconsent ? "cloudPolicy.renew" : "cloudPolicy.enable")}</Button>
              <Button isDisabled={view.pending || busy || (p.configured && !p.enabled)} onPress={() => prepare(false)}>{t("cloudPolicy.revoke")}</Button>
            </div> : null}
          </> : null}
      {view.pending ? <p className="meta" aria-live="polite">{t("cloudPolicy.pending")}</p> : null}
      {view.error ? <><p role="alert" className="meta">{t(`cloudPolicy.${view.error}`)}</p><Button isDisabled={view.pending} onPress={() => run("cloud.policy.get", scope?.project_id ? { project_id: scope.project_id } : {})}>{t("cloudPolicy.retry")}</Button></> : null}
    </div>
    {review && review.owner === owner && <ConfirmDialog key={review.confirmation.approval_id}
      open={Boolean(p?.available) && !busy && !view.pending} onOpenChange={(open) => { if (!open) setReview(null); }}
      title={t(review.args.enabled ? "cloudPolicy.consentTitle" : "cloudPolicy.revoke")}
      confirmLabel={t(review.args.enabled ? "cloudPolicy.confirm" : "cloudPolicy.revoke")}
      confirmText={review.confirmation.confirmation_token}
      onConfirm={(typed) => {
        if (typed === undefined) return;
        const { enabled, consent_version, project_id } = review.args;
        run("cloud.policy.set", { enabled, consent_version, project_id, approval_id: review.confirmation.approval_id, confirmation_token: typed.trim() });
      }}>
      {review.args.enabled ? <p>{t("cloudPolicy.consentBody")}</p> : null}
      <p>{t("cloudPolicy.project", { project: projectLabel })}</p><p>{t("cloudPolicy.version", { version: p?.current_consent_version })}</p>
    </ConfirmDialog>}
  </section>;
}
