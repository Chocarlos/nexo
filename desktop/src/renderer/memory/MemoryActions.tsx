import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isMemoryActionResult, type MemoryActionResult, type MemoryOperation, type MemoryPattern } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import { Button, ConfirmDialog } from "../ui";

interface Plan { operation: MemoryOperation; patternId?: string; result: MemoryActionResult }
export function MemoryActions({ conversationId, onChanged }: { conversationId: string; onChanged: () => void }) {
  const { t } = useTranslation("memory");
  const [patterns, setPatterns] = useState<MemoryPattern[]>([]);
  const [selected, setSelected] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState(false);
  const lifetime = useRef(new AbortController());
  const request = useCallback(async (operation: MemoryOperation, args: Record<string, unknown>, signal: AbortSignal) => {
    const bridge = getBridge(); if (!bridge?.requestView) throw new Error("unavailable");
    const response = await runRuntimeRequest(conversationId, (id) => { bridge.requestView!(conversationId, "memory.action", id, { operation, ...args }); },
      (event) => event.type === "memory.action.result" ? { result: event.result } : undefined, { signal, timeoutMs: 120_000 });
    if (!isMemoryActionResult(response.result) || response.result.operation !== operation) throw new Error("invalid-memory-action");
    return response.result;
  }, [conversationId]);
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    setBusy(true); setError(false);
    void request("status", {}, controller.signal).then((result) => { if (!controller.signal.aborted) setPatterns(result.patterns); })
      .catch(() => { if (!controller.signal.aborted) setError(true); }).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [request]);
  const act = async (operation: MemoryOperation, patternId?: string, approval?: Plan, typed?: string) => {
    if (busy) return; setBusy(true); setError(false); setNotice("");
    try {
      const result = await request(operation, { ...(patternId ? { pattern_id: patternId } : {}), ...(approval ? { approval_id: approval.result.approval_id, confirmation_token: typed ?? "" } : {}) }, lifetime.current.signal);
      if (lifetime.current.signal.aborted) return;
      setPatterns(result.patterns);
      if (result.status === "approval_required") setPlan({ operation, patternId, result });
      else { setPlan(null); setSelected(""); setNotice(result.summary); onChanged(); }
    } catch { if (!lifetime.current.signal.aborted) { setPlan(null); setError(true); } }
    finally { if (!lifetime.current.signal.aborted) setBusy(false); }
  };
  const pattern = patterns.find((p) => p.id === selected);
  // `memory-ops`, no `memory-actions`: esa clase ya es la fila de botones del editor de NEXO.md (flex) y colocaba el titulo junto a la tarjeta.
  return <section className="memory-section memory-ops" aria-labelledby="memory-actions-title" aria-busy={busy || undefined}>
    <h2 id="memory-actions-title" className="h2">{t("actions.title")}</h2>
    <div className="card memory-actions-card">
      <p className="meta">{t("actions.hint")}</p>
      {error ? <p role="alert">{t("actions.failed")}</p> : null}{notice ? <p role="status">{notice}</p> : null}
      <Button isDisabled={busy || !!plan} onPress={() => { void act("dream"); }}>{t("actions.dream")}</Button>
      <label className="memory-actions-field"><span>{t("actions.pattern")}</span><select value={selected} disabled={busy || !!plan} onChange={(e) => setSelected(e.target.value)}>
        <option value="">{t("actions.select")}</option>{patterns.map((p) => <option key={p.id} value={p.id}>{p.module} · {p.summary}</option>)}
      </select></label>
      <Button variant="danger" isDisabled={busy || !!plan || !pattern} onPress={() => { void act("forget", selected); }}>{t("actions.forget")}</Button>
    </div>
    <ConfirmDialog open={!!plan} onOpenChange={(open) => { if (!open && !busy) setPlan(null); }} title={t("actions.confirmTitle")} confirmLabel={t("actions.confirm")} confirmText={plan?.result.confirmation_token ?? undefined}
      onConfirm={(typed) => { if (plan) void act(plan.operation, plan.patternId, plan, typed); }} danger={plan?.operation === "forget"}>
      <p>{plan?.operation === "forget" ? t("actions.forgetHint") : t("actions.dreamHint")}</p>
      {plan?.operation === "forget" && pattern ? <p>{pattern.module} · {pattern.summary}</p> : null}
      <p className="meta">{t("actions.ttl")}</p>
    </ConfirmDialog>
  </section>;
}
