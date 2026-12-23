import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isModelActionResult, type ModelActionResult, type ModelOperation } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { Button, ConfirmDialog } from "../ui";

interface Profile { alias: string; provider: string; model: string; scope: string; enabled: boolean }
interface Plan { operation: ModelOperation; args: Record<string, unknown>; result: ModelActionResult }
function profilesFor(details: Record<string, unknown>): Profile[] {
  return Array.isArray(details.profiles) ? details.profiles.filter((p): p is Profile => p !== null && typeof p === "object" && typeof p.alias === "string" && typeof p.provider === "string" && typeof p.model === "string" && typeof p.scope === "string" && typeof p.enabled === "boolean") : [];
}

export function ModelManagement({ conversationId }: { conversationId: string }) {
  const { t } = useTranslation("models");
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [alias, setAlias] = useState("");
  const [model, setModel] = useState("");
  const [order, setOrder] = useState("");
  const [result, setResult] = useState<ModelActionResult | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const lifetime = useRef(new AbortController());
  const request = useCallback(async (operation: ModelOperation, args: Record<string, unknown>, signal: AbortSignal) => {
    const bridge = getBridge();
    if (!bridge?.requestView) throw new Error("unavailable");
    const response = await runRuntimeRequest(conversationId,
      (id) => { bridge.requestView!(conversationId, "model.action", id, { operation, ...args }); },
      (event) => event.type === "model.action.result" ? { result: event.result } : undefined,
      { signal, timeoutMs: operation === "download" ? 3_600_000 : 120_000 });
    if (!isModelActionResult(response.result) || response.result.operation !== operation) throw new Error("invalid-model-result");
    return response.result;
  }, [conversationId]);
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    setBusy(true); setError(false);
    void request("status", {}, controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      const rows = profilesFor(value.details); setProfiles(rows); setAlias(rows[0]?.alias ?? "");
      setOrder(Array.isArray(value.details.fallback_order) ? value.details.fallback_order.join(", ") : "");
    }).catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [request]);
  const act = async (operation: ModelOperation, args: Record<string, unknown> = {}, approved?: Plan, typed?: string) => {
    if (busy) return;
    setBusy(true); setError(false);
    try {
      const value = await request(operation, approved ? { ...args, approval_id: approved.result.approval_id, confirmation_token: typed ?? "" } : args, lifetime.current.signal);
      if (lifetime.current.signal.aborted) return;
      if (value.status === "approval_required") setPlan({ operation, args, result: value });
      else { setPlan(null); setResult(value); }
    } catch { if (!lifetime.current.signal.aborted) { setPlan(null); setError(true); } }
    finally { if (!lifetime.current.signal.aborted) setBusy(false); }
  };
  const selected = profiles.find((p) => p.alias === alias);
  const disabled = busy || !!plan;
  const benchmarks = result?.operation === "benchmark" && result.details.aliases && typeof result.details.aliases === "object" ? Object.entries(result.details.aliases as Record<string, { status?: unknown; latency_ms?: unknown; tokens_per_second?: unknown }>) : [];
  return <section className="mdl-section" aria-labelledby="mdl-manage" aria-busy={busy || undefined}>
    <h2 id="mdl-manage" className="h2">{t("management.title")}</h2>
    {error ? <p role="alert">{t("management.failed")}</p> : null}
    {result ? <p role="status">{result.summary}{typeof result.details.latency_ms === "number" ? ` · ${result.details.latency_ms} ms` : ""}</p> : null}
    <div className="card mdl-creds-card">
      <label>{t("management.profile")}<select value={alias} disabled={disabled} onChange={(e) => setAlias(e.target.value)}>{profiles.map((p) => <option key={p.alias} value={p.alias}>{p.alias} · {p.provider} · {p.scope === "cloud" ? t("management.cloud") : t("management.local")}</option>)}</select></label>
      <Button isDisabled={disabled || !selected?.enabled} onPress={() => { void act("connection", { alias }); }}>{t("management.connection")}</Button>
      <label>{t("management.model")}<input value={model} maxLength={200} placeholder={selected?.model} disabled={disabled} onChange={(e) => setModel(e.target.value)} /></label>
      <Button isDisabled={disabled || selected?.provider !== "ollama" || selected.scope !== "local" || !selected.enabled} onPress={() => { void act("download", { alias, model: model || selected!.model }); }}>{t("management.download")}</Button>
      <p className="meta">{t("management.downloadHint")}</p>
      <Button isDisabled={disabled} onPress={() => { void act("benchmark"); }}>{t("management.benchmark")}</Button>
      {benchmarks.length ? <table><caption>{t("management.benchmark")}</caption><thead><tr><th>{t("management.profile")}</th><th>{t("management.status")}</th><th>ms</th><th>tokens/s</th></tr></thead><tbody>{benchmarks.map(([id, row]) => <tr key={id}><td>{id}</td><td>{String(row.status ?? "")}</td><td>{typeof row.latency_ms === "number" ? row.latency_ms : "—"}</td><td>{typeof row.tokens_per_second === "number" ? row.tokens_per_second : "—"}</td></tr>)}</tbody></table> : null}
      <label>{t("management.fallback")}<input value={order} maxLength={1700} disabled={disabled} onChange={(e) => setOrder(e.target.value)} /></label>
      <p className="meta">{t("management.fallbackHint")}</p>
      <Button isDisabled={disabled} onPress={() => { void act("fallback", { fallback_order: order.split(",").map((v) => v.trim()).filter(Boolean) }); }}>{t("management.save")}</Button>
    </div>
    <ConfirmDialog open={!!plan} onOpenChange={(open) => { if (!open && !busy) setPlan(null); }} title={t("management.confirmTitle")}
      confirmLabel={t("management.confirm")} confirmText={plan?.result.confirmation_token ?? undefined}
      onConfirm={(typed) => { if (plan) void act(plan.operation, plan.args, plan, typed); }}>
      <p>{plan?.result.summary}</p><p>{t(`management.${plan?.operation ?? "connection"}`)} · {String(plan?.args.alias ?? "")}{plan?.args.model ? ` · ${String(plan.args.model)}` : ""}</p>
      {plan?.args.fallback_order ? <p>{(plan.args.fallback_order as string[]).join(" → ")}</p> : null}
      <p className="meta">{t("management.ttl")}</p>
    </ConfirmDialog>
  </section>;
}
