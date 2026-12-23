import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isDiagnosticsActionResult, type DiagnosticsActionResult, type DiagnosticsOperation, type DiagnosticsView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { Button, Callout, CollapsibleCard, ConfirmDialog, Pill } from "../ui";
import { useUiStore } from "../uiStore";

interface Plan { result: DiagnosticsActionResult; args: Record<string, string> }
type Block = "license" | "runtime";
interface Feedback { block: Block; ok: boolean; text: string }

/**
 * Mantenimiento humano: licencia y paquetes locales del runtime, como dos tarjetas plegables.
 * El documento de licencia vive solo en este componente, nunca en el store.
 */
export function DiagnosticsActions({ conversationId, onChanged, license: installed = null }: {
  conversationId: string;
  onChanged: () => void;
  /** Licencia que informa `diagnostics.get`; solo alimenta el estado del encabezado. */
  license?: DiagnosticsView["license"] | null;
}) {
  const { t } = useTranslation("diagnostics");
  // Llegar desde Ajustes deja abierta la tarjeta que se buscaba (se lee al montar).
  const focus = useUiStore((s) => s.diagnosticsFocus);
  const [license, setLicense] = useState("");
  const [catalog, setCatalog] = useState<DiagnosticsActionResult | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const lifetime = useRef(new AbortController());
  const fieldId = useId();
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    return () => controller.abort();
  }, []);
  const request = useCallback(async (operation: DiagnosticsOperation, args: Record<string, string> = {}) => {
    const bridge = getBridge();
    if (!bridge?.requestView) throw new Error("unavailable");
    const response = await runRuntimeRequest(conversationId,
      (id) => { bridge.requestView!(conversationId, "diagnostics.action", id, { operation, ...args }); },
      (event) => event.type === "diagnostics.action.result" ? { result: event.result } : undefined,
      { signal: lifetime.current.signal, timeoutMs: 120_000 });
    if (!isDiagnosticsActionResult(response.result) || response.result.operation !== operation) throw new Error("invalid-maintenance-result");
    return response.result;
  }, [conversationId]);
  const load = useCallback(() => {
    setBusy(true); setFeedback(null);
    void request("update.list").then((value) => { if (!lifetime.current.signal.aborted) setCatalog(value); })
      .catch(() => { if (!lifetime.current.signal.aborted) setFeedback({ block: "runtime", ok: false, text: t("maintenance.failed") }); })
      .finally(() => { if (!lifetime.current.signal.aborted) setBusy(false); });
  }, [request, t]);
  useEffect(load, [load]);

  const act = (operation: DiagnosticsOperation, args: Record<string, string>, approved?: Plan, typed?: string) => {
    if (busy) return;
    const block: Block = operation.startsWith("license.") ? "license" : "runtime";
    setBusy(true); setFeedback(null);
    const payload = approved ? { ...args, approval_id: approved.result.approval_id!, confirmation_token: typed ?? "" } : args;
    void request(operation, payload).then((value) => {
      if (lifetime.current.signal.aborted) return;
      if (value.status === "approval_required") { setPlan({ result: value, args }); return; }
      setPlan(null);
      setFeedback({ block, ok: true, text: t(`maintenance.status.${value.status}`) });
      if (operation.startsWith("license.")) setLicense("");
      onChanged();
      if (value.status === "applied" || value.status === "rolled_back") {
        void request("update.list").then((next) => { if (!lifetime.current.signal.aborted) setCatalog(next); }).catch(() => {});
      }
    }).catch(() => { if (!lifetime.current.signal.aborted) { setPlan(null); setFeedback({ block, ok: false, text: t("maintenance.failed") }); } })
      .finally(() => { if (!lifetime.current.signal.aborted) setBusy(false); });
  };

  const note = (block: Block) => feedback?.block === block
    ? <Callout tone={feedback.ok ? "ok" : "bad"} icon={feedback.ok ? "check" : "alert"} role={feedback.ok ? "status" : "alert"}>{feedback.text}</Callout>
    : null;
  const locked = busy || !!plan;
  const signature = (status: string) => <Pill tone={status === "valid" ? "ok" : "warn"}>{t(`maintenance.signature.${status}`, { defaultValue: status })}</Pill>;
  const licenseStatus = installed
    ? <Pill tone={installed.degraded_to_free ? "warn" : installed.edition === "free" ? "mut" : "ok"}>{installed.edition}</Pill>
    : undefined;
  const runtimeStatus = catalog
    ? catalog.packages.length > 0
      ? <Pill tone="acc">{t("maintenance.packagesCount", { count: catalog.packages.length })}</Pill>
      : <Pill tone="mut">{t("maintenance.packagesNone")}</Pill>
    : undefined;

  return <>
    <CollapsibleCard id="dg-license" defaultExpanded={focus === "license"} icon="badge" title={t("maintenance.licenseTitle")} summary={t("maintenance.licenseSummary")} status={licenseStatus}>
      {note("license")}
      <div className="ui-field">
        <label className="ui-field__label" htmlFor={fieldId}>{t("maintenance.licenseDocument")}</label>
        <textarea id={fieldId} className="field area mono" value={license} rows={5} spellCheck={false} autoComplete="off" maxLength={65536}
          placeholder={t("maintenance.licensePlaceholder")} disabled={locked} onChange={(event) => setLicense(event.target.value)} />
        <p className="ui-field__hint">{t("maintenance.licenseHint")}</p>
      </div>
      <div className="ui-actions">
        <Button variant="primary" isDisabled={locked || !license.trim()} onPress={() => act("license.import", { license })}>{t("maintenance.import")}</Button>
        <Button variant="danger" isDisabled={locked} onPress={() => act("license.clear", {})}>{t("maintenance.clear")}</Button>
      </div>
    </CollapsibleCard>

    <CollapsibleCard id="dg-updates" defaultExpanded={focus === "updates"} icon="box" title={t("maintenance.runtimeUpdates")} summary={t("maintenance.runtimeSummary")} status={runtimeStatus}>
      {note("runtime")}
      <p className="dg-text">{t("maintenance.offline")}</p>
      {catalog?.inbox ? (
        <div className="ui-field">
          <span className="ui-field__label">{t("maintenance.inboxLabel")}</span>
          <code className="code dg-path">{catalog.inbox}</code>
          <p className="ui-field__hint">{t("maintenance.inboxHint")}</p>
        </div>
      ) : null}
      {catalog && !catalog.apply_available
        ? <Callout icon="info">{t(`maintenance.reason.${catalog.reason}`, { defaultValue: t("maintenance.notConfigured") })}</Callout>
        : null}
      <div className="ui-actions">
        <Button icon="refresh" isDisabled={locked} onPress={load}>{t("maintenance.refresh")}</Button>
      </div>
      {catalog?.packages.length === 0 ? <p className="dg-text">{t("maintenance.noPackages")}</p> : null}
      {catalog && catalog.packages.length > 0 ? (
        <div className="dg-group">
          <h4 className="lbl">{t("maintenance.packages")}</h4>
          <ul className="dg-inset dg-rows">{catalog.packages.map((item) => <li key={item.id}>
            <div className="dg-rows__text">
              <span className="dg-rows__title">{item.id}</span>
              <span className="dg-rows__meta">{item.version} · {item.channel}</span>
            </div>
            {signature(item.signature_status)}
            <div className="dg-rows__actions">
              <Button size="sm" isDisabled={locked} onPress={() => act("update.check", { package_id: item.id })}>{t("maintenance.check")}</Button>
              <Button size="sm" variant="primary" isDisabled={locked || !catalog.apply_available || item.signature_status !== "valid"} onPress={() => act("update.apply", { package_id: item.id })}>{t("maintenance.apply")}</Button>
            </div>
          </li>)}</ul>
        </div>
      ) : null}
      {catalog && catalog.rollback_versions.length > 0 ? (
        <div className="dg-group">
          <h4 className="lbl">{t("maintenance.rollbacks")}</h4>
          <ul className="dg-inset dg-rows">{catalog.rollback_versions.map((version) => <li key={version}>
            <div className="dg-rows__text">
              <span className="dg-rows__title">{version}</span>
              <span className="dg-rows__meta">{t("maintenance.rollbackMeta")}</span>
            </div>
            <div className="dg-rows__actions">
              <Button size="sm" variant="danger" isDisabled={locked} onPress={() => act("update.rollback", { version })}>{t("maintenance.rollback")}</Button>
            </div>
          </li>)}</ul>
        </div>
      ) : null}
    </CollapsibleCard>

    <ConfirmDialog open={plan !== null} onOpenChange={(open) => { if (!open && !busy) { setPlan(null); } }}
      title={t("maintenance.confirmTitle")} confirmLabel={t("maintenance.confirm")} cancelLabel={t("maintenance.cancel")}
      onConfirm={(typed) => { if (plan) act(plan.result.operation, plan.args, plan, typed); }}
      confirmText={plan?.result.confirmation_token ?? undefined} danger>
      <p>{t(`maintenance.operation.${plan?.result.operation ?? "license.import"}`)}</p>
      {plan?.result.update ? <p className="mono">{plan.result.update.version} · {plan.result.update.archive_sha256}</p> : null}
    </ConfirmDialog>
  </>;
}
