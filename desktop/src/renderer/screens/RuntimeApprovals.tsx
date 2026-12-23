import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isApprovalActionResult, type ApprovalActionResult, type ApprovalItem } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { i18n } from "../i18n";
import { runRuntimeRequest } from "../runtimeTool";
import { Button, ConfirmDialog } from "../ui";

const messages = {
  es: { title: "Cola persistida y solicitudes de herramientas", refresh: "Actualizar cola", review: "Revisar solicitud", failed: "No se pudo consultar o resolver la solicitud; actualiza la cola.", empty: "No hay solicitudes pendientes en los proyectos abiertos.", risk: "Riesgo", unknown: "sin evaluar", high: "alto", medium: "medio", low: "bajo", project: "Proyecto", job: "Job", confirm: "Confirmar decisión MCP", approve: "Aprobar", reject: "Rechazar", grant: "Grant de un uso. La solicitud conserva su TTL y solo autoriza el payload cuyo hash se muestra.", opened: "Solicitud abierta en el detalle: revisa su contexto antes de aprobar o rechazar.", tool: "Herramienta", expires: "Vence", approved: "Solicitud MCP aprobada para un uso", rejected: "Solicitud MCP rechazada" },
  en: { title: "Persisted queue and tool requests", refresh: "Refresh queue", review: "Review request", failed: "Unable to read or resolve this request; refresh the queue.", empty: "No pending requests in open projects.", risk: "Risk", unknown: "unassessed", high: "high", medium: "medium", low: "low", project: "Project", job: "Job", confirm: "Confirm MCP decision", approve: "Approve", reject: "Reject", grant: "Single-use grant. The request keeps its TTL and only authorizes the payload whose hash is shown.", opened: "Request opened in the detail: review its context before approving or rejecting.", tool: "Tool", expires: "Expires", approved: "MCP request approved for one use", rejected: "MCP request rejected" },
};
for (const [language, resource] of Object.entries(messages)) i18n.addResourceBundle(language, "approvalCenter", resource, true, false);

export function RuntimeApprovals({ conversationId, controls, onOpened, onCount }: { conversationId: string; controls: boolean; onOpened: (id: string) => void; onCount?: (count: number) => void }) {
  const { t } = useTranslation("approvalCenter");
  const [items, setItems] = useState<ApprovalItem[]>([]);
  // El contenedor (Bandeja) muestra cuantas solicitudes persistidas hay sin tener que cargar la cola.
  useEffect(() => { onCount?.(items.length); }, [items.length, onCount]);
  const [output, setOutput] = useState("");
  const [plan, setPlan] = useState<{ item: ApprovalItem; result: ApprovalActionResult; decision: "approve" | "reject" } | null>(null);
  const [candidate, setCandidate] = useState<{ item: ApprovalItem; result: ApprovalActionResult } | null>(null);
  const [busy, setBusy] = useState(false); const [error, setError] = useState(false); const [notice, setNotice] = useState("");
  const lifetime = useRef(new AbortController()); const sequence = useRef(0);
  const query = useCallback((kind: "approval.list" | "approval.get" | "approval.action", args: Record<string, unknown>, signal: AbortSignal) => {
    const bridge = getBridge();
    if (!bridge?.requestView) return Promise.reject(new Error("unavailable"));
    return runRuntimeRequest(conversationId, (id) => { bridge.requestView!(conversationId, kind, id, args); }, (event) => {
      if (kind === "approval.list" && event.type === "approval.list.result") return { items: event.items };
      if (kind === "approval.get" && event.type === "approval.get.result") return { item: event.item };
      if (kind === "approval.action" && event.type === "approval.action.result") return { result: event.result };
      return undefined;
    }, { signal, timeoutMs: kind === "approval.action" && args.operation === "approve" ? 315_000 : 30_000 });
  }, [conversationId]);
  const load = useCallback(async (signal: AbortSignal) => {
    const revision = ++sequence.current;
    try {
      const response = await query("approval.list", {}, signal);
      if (!signal.aborted && revision === sequence.current && Array.isArray(response.items)) { setItems(response.items as ApprovalItem[]); setError(false); }
    } catch { if (!signal.aborted && revision === sequence.current) setError(true); }
  }, [query]);
  useEffect(() => {
    const controller = new AbortController(); lifetime.current = controller;
    void load(controller.signal);
    const dispose = getBridge()?.onEvent((event) => { if (["approval", "tool.approval", "turn.end", "tool.result"].includes(event.type)) void load(controller.signal); });
    return () => { controller.abort(); dispose?.(); };
  }, [load]);
  const review = async (item: ApprovalItem) => {
    if (busy) return; setBusy(true); setError(false); setCandidate(null); setNotice("");
    try {
      const fresh = await query("approval.get", { approval_id: item.id }, lifetime.current.signal);
      if (!fresh.item) throw new Error("obsolete");
      const response = await query("approval.action", { operation: "open", approval_id: item.id }, lifetime.current.signal);
      if (lifetime.current.signal.aborted || !isApprovalActionResult(response.result)) return;
      if (response.result.status === "approval_required") setCandidate({ item, result: response.result });
      else if (response.result.target_conversation_id) { onOpened(response.result.target_conversation_id); setNotice("opened"); }
    } catch { if (!lifetime.current.signal.aborted) setError(true); }
    finally { if (!lifetime.current.signal.aborted) setBusy(false); }
  };
  const decide = async (typed?: string) => {
    if (!plan || busy) return; setBusy(true); setError(false);
    try {
      const response = await query("approval.action", { operation: plan.decision, approval_id: plan.item.id, grant_id: plan.result.approval_id, confirmation_token: typed ?? "" }, lifetime.current.signal);
      if (lifetime.current.signal.aborted || !isApprovalActionResult(response.result)) return;
      setOutput(typeof response.result.details.output === "string" ? response.result.details.output : "");
      setNotice(response.result.status); setPlan(null); setCandidate(null); await load(lifetime.current.signal);
    } catch { if (!lifetime.current.signal.aborted) { setError(true); setPlan(null); setCandidate(null); } }
    finally { if (!lifetime.current.signal.aborted) setBusy(false); }
  };
  return <section className="card inbox-queue" aria-labelledby="runtime-approvals-title" aria-busy={busy || undefined}>
    <h2 id="runtime-approvals-title" className="h3">{t("title")}</h2>
    <Button isDisabled={busy} onPress={() => { void load(lifetime.current.signal); }}>{t("refresh")}</Button>
    {error ? <p role="alert">{t("failed")}</p> : null}{notice ? <p role="status">{t(notice)}</p> : null}
    {output ? <pre className="mono library-command-hint">{output}</pre> : null}
    {!items.length && !error ? <p className="meta">{t("empty")}</p> : null}
    <ul>{items.map((item) => <li key={item.id}>
      <p>{item.summary}</p><p className="meta">{item.source} · {t("risk")}: {t(["low", "medium", "high"].includes(item.risk) ? item.risk : "unknown")} · {item.created_at}</p>
      <p className="meta">{t("project")}: {item.project_id}{item.job_id ? ` · ${t("job")}: ${item.job_id}` : ""}</p>
      {controls ? <Button isDisabled={busy || !!plan} onPress={() => { void review(item); }}>{t("review")}</Button> : null}
    </li>)}</ul>
    {candidate ? <div role="region" aria-label={t("confirm")}><p>{candidate.item.summary}</p><p>{t("tool")}: {String(candidate.result.details.tool ?? "")}</p><p>SHA-256: {String(candidate.result.details.payload_digest ?? "")}</p><p>{t("risk")}: {String(candidate.result.details.risk_class ?? "")}</p><p>{t("expires")}: {candidate.result.expires_at}</p><p>{t("grant")}</p>
      <Button isDisabled={busy || !!plan} onPress={() => setPlan({ ...candidate, decision: "approve" })}>{t("approve")}</Button>
      <Button isDisabled={busy || !!plan} onPress={() => setPlan({ ...candidate, decision: "reject" })}>{t("reject")}</Button>
    </div> : null}
    <ConfirmDialog open={!!plan} onOpenChange={(open) => { if (!open && !busy) setPlan(null); }} title={t("confirm")} confirmLabel={t(plan?.decision === "reject" ? "reject" : "approve")} confirmText={plan?.result.confirmation_token ?? undefined} onConfirm={(typed) => { void decide(typed); }}>
      <p>{plan?.item.summary}</p><p>{t("grant")}</p><p>{t("expires")}: {plan?.result.expires_at}</p>
    </ConfirmDialog>
  </section>;
}
