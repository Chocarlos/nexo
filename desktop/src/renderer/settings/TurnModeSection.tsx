import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { TURN_MODES, isTurnMode, type TurnModeState } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { requestResponseMode } from "./turnModeRuntime";

type State = { owner: string; config: TurnModeState | null; pending: boolean; error: "busy" | "failed" | null };

export function TurnModeSection() {
  const { t } = useTranslation("execution");
  const id = useNexoStore((s) => s.activeConversationId);
  const scope = useNexoStore((s) => id ? s.conversationsById[id]?.summary : undefined);
  const enabled = useNexoStore((s) => s.sidecarState === "ready" && (s.capabilities?.features as Record<string, unknown> | undefined)?.response_modes === 1);
  const busy = useNexoStore((s) => s.turnInFlight || s.sendPending);
  const owner = JSON.stringify([id, scope?.project_id, scope?.primary_working_directory, enabled]);
  const currentOwner = useRef(owner);
  currentOwner.current = owner;
  const active = useRef<AbortController | null>(null);
  const [state, setState] = useState<State>({ owner, config: null, pending: false, error: null });
  const view = state.owner === owner ? state : { owner, config: null, pending: Boolean(id && enabled), error: null };

  const run = useCallback((kind: "mode.get" | "mode.set", args: Record<string, unknown> = {}) => {
    if (!id || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setState((old) => ({ owner, config: old.owner === owner ? old.config : null, pending: true, error: null }));
    requestResponseMode(id, kind, args, controller.signal)
      .then((config) => {
        if (!controller.signal.aborted && currentOwner.current === owner) setState({ owner, config, pending: false, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && currentOwner.current === owner) setState((old) => ({ ...old, owner, pending: false, error: error instanceof Error && error.message === "busy" ? "busy" : "failed" }));
      })
      .finally(() => { if (active.current === controller) active.current = null; });
  }, [id, owner]);

  useEffect(() => {
    active.current?.abort(); active.current = null;
    setState({ owner, config: null, pending: false, error: null });
    if (enabled && id) run("mode.get");
    return () => { active.current?.abort(); active.current = null; };
  }, [owner, enabled, id, run]);

  return <section className="card" aria-labelledby="response-mode-title">
    <div className="set">
      <div className="txt"><b id="response-mode-title">{t("responseMode.title")}</b><span>{t("responseMode.hint")}</span></div>
      {!id ? <span className="meta">{t("responseMode.noConversation")}</span>
        : !enabled ? <span className="meta">{t("responseMode.unavailable")}</span>
          : view.config ? <select className="field" aria-label={t("responseMode.title")} value={view.config.control === "pinned" ? view.config.pinned_mode! : "auto"} disabled={view.pending || busy}
            onChange={(event) => {
              const value = event.currentTarget.value;
              if (value === "auto") run("mode.set", { control: "auto" });
              else if (isTurnMode(value)) run("mode.set", { control: "pinned", mode: value });
            }}>
            <option value="auto">{t("responseMode.auto")}</option>
            {TURN_MODES.map((mode) => <option key={mode} value={mode}>{t(`responseMode.${mode}`)}</option>)}
          </select> : null}
    </div>
    {view.config?.effective_mode ? <p className="meta">{t("responseMode.lastUsed", { mode: t(`responseMode.${view.config.effective_mode}`) })}</p> : null}
    {enabled && id ? <div aria-live="polite">
      {view.pending ? <p className="meta">{t("responseMode.pending")}</p> : null}
      {view.error ? <><p className="meta" role="alert">{t(`responseMode.${view.error}`)}</p><button className="btn" type="button" onClick={() => run("mode.get")}>{t("responseMode.retry")}</button></> : null}
    </div> : null}
  </section>;
}
