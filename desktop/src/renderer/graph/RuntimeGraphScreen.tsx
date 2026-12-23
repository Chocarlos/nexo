import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { Button } from "../ui";
import { GraphScreen } from "./GraphScreen";
import { parseGraphSnapshot, parseRuntimeAnswer, parseRuntimeImpact, parseRuntimeSubgraph, requestGraph } from "./runtimeGraph";
import { downloadJson, safeFileName } from "./exportFile";
import type { GraphAnswer, GraphSnapshot, GraphSubgraphExport } from "./model";
import { insertGraphContext, openGraphFile, runGraphTests } from "./runtimeActions";

/** Production composition; component previews may still inject their own snapshot. */
export function RuntimeGraphScreen() {
  const { t } = useTranslation("graph");
  const id = useNexoStore((state) => state.activeConversationId);
  const ready = useNexoStore((state) => state.sidecarState === "ready");
  const features = useNexoStore((state) => state.capabilities?.features as Record<string, unknown> | undefined);
  const root = useNexoStore((state) => id ? state.conversationsById[id]?.summary.primary_working_directory : null);
  const project = useNexoStore((state) => id ? state.conversationsById[id]?.summary.project_id : null);
  const enabled = ready && !!id && features?.code_graph === 1;
  const owner = JSON.stringify([id, root, project]);
  const isCurrent = () => {
    const state = useNexoStore.getState();
    const summary = state.activeConversationId ? state.conversationsById[state.activeConversationId]?.summary : undefined;
    const currentFeatures = state.capabilities?.features as Record<string, unknown> | undefined;
    return state.sidecarState === "ready" && currentFeatures?.code_graph === 1 &&
      JSON.stringify([state.activeConversationId, summary?.primary_working_directory, summary?.project_id]) === owner;
  };
  const actionScope = useRef(new AbortController());
  useEffect(() => {
    const scope = new AbortController(); actionScope.current = scope;
    return () => scope.abort();
  }, [owner, enabled]);
  const [received, setReceived] = useState<{ owner: string; snapshot: GraphSnapshot } | null>(null);
  const snapshot = enabled && received?.owner === owner ? received.snapshot : null;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ owner: string; text: string } | null>(null);
  const actionBusy = useRef(false);
  const current = useRef<AbortController | null>(null);
  const poll = useRef<ReturnType<typeof setTimeout> | null>(null);
  const load = useCallback((rebuild = false): void => {
    if (poll.current) clearTimeout(poll.current);
    current.current?.abort();
    const controller = new AbortController(); current.current = controller;
    if (rebuild) setReceived(null);
    setError(null);
    if (!enabled || !id) { setLoading(false); return; }
    setLoading(true);
    void requestGraph(id, rebuild ? "graph.rebuild" : "graph.get", {}, controller.signal)
      .then((payload) => {
        if (controller.signal.aborted) return;
        const parsed = parseGraphSnapshot(payload);
        setReceived(parsed ? { owner, snapshot: parsed } : null);
        if (!parsed) setError(payload.available === false ? t("runtime.disabled") : t("runtime.notReady"));
        if (payload.building === true) poll.current = setTimeout(() => load(), 500);
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        const message = failure instanceof Error ? failure.message : String(failure);
        setError(["disconnected", "busy", "timeout"].includes(message) ? t(`runtime.${message}`) : message);
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [id, enabled, owner, t]);
  useEffect(() => { load(); return () => { current.current?.abort(); if (poll.current) clearTimeout(poll.current); }; }, [load]);
  const ask = async (question: string, { selectedId }: { selectedId: string | null }): Promise<GraphAnswer> => {
    if (!id) throw new Error("unavailable");
    const answer = await requestGraph(id, "graph.ask", { question, ...(selectedId ? { selected_id: selectedId } : {}) }, actionScope.current.signal);
    if (!isCurrent()) throw new Error("aborted");
    return parseRuntimeAnswer(answer, (key, values) => t(key, values));
  };
  const exportSelected = async (selection: GraphSubgraphExport): Promise<GraphSubgraphExport> => {
    if (!enabled || !id || !snapshot?.nodes.some((node) => node.id === selection.root)) throw new Error("unavailable");
    const scope = actionScope.current;
    const payload = await requestGraph(id, "graph.subgraph", { root: selection.root, max_nodes: 50 }, scope.signal);
    if (scope.signal.aborted || !isCurrent()) throw new Error("aborted");
    const exported = parseRuntimeSubgraph(payload, selection.root);
    if (!downloadJson(`grafo-${safeFileName(selection.root)}.json`, exported)) throw new Error("download-failed");
    return exported;
  };
  const getImpact = useCallback(async (path: string, signal: AbortSignal) => {
    if (!enabled || !id) throw new Error("unavailable");
    const payload = await requestGraph(id, "graph.impact", { paths: [path] }, signal);
    if (!isCurrent()) throw new Error("aborted");
    return parseRuntimeImpact(payload, path);
  }, [enabled, id, owner]);
  const perform = async (action: () => Promise<string>) => {
    if (!enabled || !id || !isCurrent() || actionBusy.current) return;
    actionBusy.current = true;
    setNotice({ owner, text: t("runtime.actionWorking") });
    try {
      const result = await action();
      if (isCurrent()) setNotice({ owner, text: t(`runtime.action_${result}`) });
    } catch (failure) {
      if (!isCurrent()) return;
      const message = failure instanceof Error ? failure.message : "error";
      setNotice({ owner, text: t(message === "unsaved-file" ? "runtime.unsavedFile" : message === "awaiting-approval" ? "runtime.action_awaiting-approval" : "runtime.actionFailed") });
    } finally { actionBusy.current = false; }
  };
  return <>
    {notice?.owner === owner ? <p role="status" className="meta">{notice.text}</p> : null}
    {enabled && !snapshot && !loading ? <Button onPress={() => load(true)}>{t("rebuild")}</Button> : null}
    <GraphScreen key={owner} snapshot={snapshot} loading={loading} error={error} onRetry={() => load()} onRebuild={enabled ? () => load(true) : undefined} onAskGraph={enabled ? ask : undefined} onExportSubgraph={enabled ? exportSelected : undefined} onGetImpact={enabled ? getImpact : undefined}
      onOpenFile={enabled && id ? (path) => { void perform(async () => { await openGraphFile(id, owner, path, actionScope.current.signal); return "opened"; }); } : undefined}
      onUseAsContext={enabled && id ? (nodeId) => { void perform(async () => {
        const node = snapshot?.nodes.find((item) => item.id === nodeId);
        if (!node) throw new Error("invalid-node");
        await insertGraphContext(id, owner, node.path, actionScope.current.signal, (path) => t("runtime.contextHeading", { path }));
        return "context";
      }); } : undefined}
      onRunTests={enabled && id ? (tests) => { void perform(async () => {
        const paths = tests.map((test) => {
          const node = snapshot?.nodes.find((item) => item.id === test);
          if (!node) throw new Error("invalid-test");
          return node.path;
        });
        return runGraphTests(id, owner, paths, actionScope.current.signal);
      }); } : undefined}
    />
  </>;
}
