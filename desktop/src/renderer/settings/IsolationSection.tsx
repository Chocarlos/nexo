import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { SANDBOX_MODES, SANDBOX_PROVIDERS, SANDBOX_SESSIONS, isSandboxMode, isSandboxSession, type IsolationPreferences, type IsolationView, type SettingsConfirmation } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { ConfirmDialog, Pill, Segmented, Switch } from "../ui";
import { requestIsolation } from "./isolationRuntime";

type State = { owner: string; view: IsolationView | null; pending: boolean; error: "busy" | "failed" | "invalid" | null };
type Draft = Pick<IsolationPreferences, "provider" | "image" | "memory" | "cpus"> & { pids_limit: string };

const draftOf = (p: IsolationPreferences): Draft => ({ provider: p.provider, image: p.image, memory: p.memory, cpus: p.cpus, pids_limit: String(p.pids_limit) });

export function IsolationSection() {
  const { t } = useTranslation("execution");
  const id = useNexoStore((s) => s.activeConversationId);
  const enabled = useNexoStore((s) => s.sidecarState === "ready" && (s.capabilities?.features as Record<string, unknown> | undefined)?.isolation_settings === 1);
  const owner = JSON.stringify([id, enabled]);
  const currentOwner = useRef(owner);
  currentOwner.current = owner;
  const active = useRef<AbortController | null>(null);
  const pollTimer = useRef<number | null>(null);
  const pollTries = useRef(0);
  const [state, setState] = useState<State>({ owner, view: null, pending: false, error: null });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [review, setReview] = useState<{ owner: string; args: Record<string, unknown>; confirmation: SettingsConfirmation } | null>(null);
  const view = state.owner === owner ? state : { owner, view: null, pending: Boolean(id && enabled), error: null };

  const run = useCallback((kind: "isolation.get" | "isolation.set", args: Record<string, unknown> = {}) => {
    if (!id || active.current || currentOwner.current !== owner) return;
    if (pollTimer.current !== null) { window.clearTimeout(pollTimer.current); pollTimer.current = null; }
    const controller = new AbortController();
    active.current = controller;
    setState((old) => ({ owner, view: old.owner === owner ? old.view : null, pending: true, error: null }));
    requestIsolation(id, kind, args, controller.signal)
      .then(({ confirmation, ...next }) => {
        if (controller.signal.aborted || currentOwner.current !== owner) return;
        if (confirmation) {
          const changes = { ...args };
          delete changes.prepare;
          setReview({ owner, args: changes, confirmation });
          setState({ owner, view: next, pending: false, error: null });
          return;
        }
        setState({ owner, view: next, pending: false, error: null });
        setDraft(draftOf(next.preferences));
        // Tier aun en sondeo (WSL2 fria puede tardar ~25 s): re-consultar en vez de
        // mostrar un estado final enganoso. Tope de reintentos para no rondar siempre.
        if (next.status?.reason === "detecting" && pollTries.current < 12) {
          pollTries.current += 1;
          pollTimer.current = window.setTimeout(() => { run("isolation.get"); }, 2500);
        }
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || currentOwner.current !== owner) return;
        const message = error instanceof Error ? error.message : "";
        setState((old) => ({ ...old, owner, pending: false, error: message === "busy" ? "busy" : message.includes("isolation.set") ? "invalid" : "failed" }));
      })
      .finally(() => { if (active.current === controller) active.current = null; });
  }, [id, owner]);

  useEffect(() => {
    active.current?.abort(); active.current = null;
    if (pollTimer.current !== null) { window.clearTimeout(pollTimer.current); pollTimer.current = null; }
    pollTries.current = 0;
    setState({ owner, view: null, pending: false, error: null });
    setDraft(null); setReview(null);
    if (enabled && id) run("isolation.get");
    return () => {
      active.current?.abort(); active.current = null;
      if (pollTimer.current !== null) { window.clearTimeout(pollTimer.current); pollTimer.current = null; }
    };
  }, [owner, enabled, id, run]);

  const current = view.view;
  const prefs = current?.preferences;
  const changed: Record<string, unknown> = {};
  if (prefs && draft) {
    if (draft.provider !== prefs.provider) changed.provider = draft.provider;
    if (draft.image.trim() !== prefs.image) changed.image = draft.image.trim();
    if (draft.memory.trim() !== prefs.memory) changed.memory = draft.memory.trim();
    if (draft.cpus.trim() !== prefs.cpus) changed.cpus = draft.cpus.trim();
    const pids = Number(draft.pids_limit);
    if (Number.isInteger(pids) && pids >= 16 && pids <= 32768 && pids !== prefs.pids_limit) changed.pids_limit = pids;
  }
  const status = current?.status;
  const prepare = (args: Record<string, unknown>) => run("isolation.set", { ...args, prepare: true });
  return <section className="card" aria-labelledby="isolation-title">
    <div className="set">
      <div className="txt"><b id="isolation-title">{t("isolation.title")}</b><span>{t("isolation.hint")}</span></div>
    </div>
    {!id ? <p className="meta">{t("isolation.noConversation")}</p>
      : !enabled ? <p className="meta">{t("isolation.unavailable")}</p>
        : current && prefs ? <>
          <div className="set">
            <div className="txt"><b>{t("isolation.tier")}</b><span>{status?.reason === "detecting" ? t("isolation.detectingHint") : status?.reason ?? t("isolation.noReason")}</span></div>
            <Pill tone={status?.can_execute ? "ok" : "warn"}>{status?.reason === "detecting" ? t("isolation.detecting") : status?.can_execute ? t("isolation.active", { tier: `${status.kind}/${status.provider}` }) : t("isolation.inactive")}</Pill>
          </div>
          <div className="set">
            <div className="txt"><b id="isolation-mode">{t("isolation.mode")}</b><span>{t(`isolation.modeHint.${prefs.mode}`)}</span></div>
            <Segmented aria-label={t("isolation.mode")} value={prefs.mode} isDisabled={view.pending}
              options={SANDBOX_MODES.map((mode) => ({ id: mode, label: t(`isolation.modes.${mode}`) }))}
              onChange={(value) => { if (isSandboxMode(value)) prepare({ mode: value }); }} />
          </div>
          <div className="set">
            <div className="txt"><b id="isolation-session">{t("isolation.session")}</b><span>{t("isolation.sessionHint")}</span></div>
            <Segmented aria-label={t("isolation.session")} value={prefs.session} isDisabled={view.pending}
              options={SANDBOX_SESSIONS.map((session) => ({ id: session, label: t(`isolation.sessions.${session}`) }))}
              onChange={(value) => { if (isSandboxSession(value)) prepare({ session: value }); }} />
          </div>
          <div className="set">
            <div className="txt"><b id="isolation-host">{t("isolation.hostOnApproval")}</b><span>{t("isolation.hostOnApprovalHint")}</span></div>
            <Switch aria-label={t("isolation.hostOnApproval")} isSelected={prefs.host_on_approval} isDisabled={view.pending}
              onChange={(selected) => prepare({ host_on_approval: selected })} />
          </div>
          {review && review.owner === owner && <ConfirmDialog key={review.confirmation.approval_id}
            open={!view.pending} onOpenChange={(open) => { if (!open) setReview(null); }}
            title={t(review.args.host_on_approval ? "isolation.hostConfirmTitle" : "isolation.title")}
            confirmLabel={t("isolation.apply")} confirmText={review.confirmation.confirmation_token}
            onConfirm={(typed) => {
              if (typed !== undefined) run("isolation.set", { ...review.args, approval_id: review.confirmation.approval_id, confirmation_token: typed.trim() });
            }}>
            {review.args.host_on_approval === true && <p>{t("isolation.hostConfirmBody")}</p>}
            <p>{Object.entries(review.args).map(([name, value]) => name + "=" + String(value)).join(", ")}</p>
          </ConfirmDialog>}
          {draft ? <form className="iso-advanced" aria-label={t("isolation.advanced")} onSubmit={(event) => { event.preventDefault(); if (Object.keys(changed).length > 0) prepare(changed); }}>
            <label>{t("isolation.provider")}
              <select className="field" value={draft.provider} disabled={view.pending} onChange={(event) => setDraft({ ...draft, provider: event.currentTarget.value as IsolationPreferences["provider"] })}>
                {SANDBOX_PROVIDERS.map((provider) => <option key={provider} value={provider}>{t(`isolation.providers.${provider}`)}</option>)}
              </select>
            </label>
            <label>{t("isolation.image")}
              <input className="field" value={draft.image} disabled={view.pending} maxLength={200} onChange={(event) => setDraft({ ...draft, image: event.currentTarget.value })} />
            </label>
            <label>{t("isolation.memory")}
              <input className="field" value={draft.memory} disabled={view.pending} maxLength={20} onChange={(event) => setDraft({ ...draft, memory: event.currentTarget.value })} />
            </label>
            <label>{t("isolation.cpus")}
              <input className="field" value={draft.cpus} disabled={view.pending} maxLength={20} onChange={(event) => setDraft({ ...draft, cpus: event.currentTarget.value })} />
            </label>
            <label>{t("isolation.pids")}
              <input className="field" inputMode="numeric" value={draft.pids_limit} disabled={view.pending} maxLength={5} onChange={(event) => setDraft({ ...draft, pids_limit: event.currentTarget.value })} />
            </label>
            <button className="btn" type="submit" disabled={view.pending || Object.keys(changed).length === 0}>{t("isolation.apply")}</button>
          </form> : null}
          {current.restart_required ? <p className="meta" role="status">{t("isolation.restart")}</p> : null}
          {current.env_locked.length > 0 ? <p className="meta">{t("isolation.envLocked", { names: current.env_locked.join(", ") })}</p> : null}
        </> : null}
    {enabled && id ? <div aria-live="polite">
      {view.pending ? <p className="meta">{t("isolation.pending")}</p> : null}
      {view.error ? <><p className="meta" role="alert">{t(`isolation.${view.error}`)}</p><button className="btn" type="button" onClick={() => run("isolation.get")}>{t("isolation.retry")}</button></> : null}
    </div> : null}
  </section>;
}
