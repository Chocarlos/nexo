import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";
import type { GraphRequest } from "../../shared/protocol";
import { EDGE_KINDS, NODE_KINDS, type GraphSnapshot, type GraphNodeData, type GraphEdgeData, type GraphSubgraphExport, type RuntimeGraphImpact, type GraphAnswer } from "./model";

export function requestGraph(conversationId: string, kind: GraphRequest["type"], args: Record<string, unknown> = {}, signal?: AbortSignal): Promise<Record<string, unknown>> {
  const bridge = getBridge();
  if (!bridge?.requestGraph) return Promise.reject(new Error("unavailable"));
  return runRuntimeRequest(conversationId, (id) => { bridge.requestGraph!(conversationId, kind, args, id); }, (event) => {
    if ((kind === "graph.get" || kind === "graph.rebuild") && event.type === "graph.snapshot") return event.snapshot;
    if (kind === "graph.impact" && event.type === "graph.impact.result") return event.impact;
    if (kind === "graph.subgraph" && event.type === "graph.subgraph.result") return event.subgraph;
    if (kind === "graph.ask" && event.type === "graph.answer") return event.answer;
    return undefined;
  }, { signal, requestId: `desktop-graph-${globalThis.crypto.randomUUID()}`, timeoutMs: kind === "graph.rebuild" ? 120_000 : 30_000 });
}

export function parseGraphSnapshot(payload: Record<string, unknown>): GraphSnapshot | null {
  if (payload.available === false) return null;
  const builtEmpty = typeof payload.builtAt === "string" && !!payload.builtAt && payload.building !== true && payload.build_aborted !== true && payload.truncated !== true;
  if (payload.ready === false && !builtEmpty) return null;
  if (!Array.isArray(payload.nodes) || payload.nodes.length > 2000 || !Array.isArray(payload.edges) || payload.edges.length > 8000) throw new Error("invalid-graph");
  const ids = new Set<string>();
  const nodes: GraphNodeData[] = payload.nodes.map((raw: unknown) => {
    if (!raw || typeof raw !== "object") throw new Error("invalid-node");
    const n = raw as Record<string, unknown>;
    if (typeof n.id !== "string" || !n.id || ids.has(n.id) || typeof n.path !== "string" || typeof n.name !== "string" || !NODE_KINDS.includes(n.kind as GraphNodeData["kind"])) throw new Error("invalid-node");
    ids.add(n.id);
    const risk = n.riskScore;
    if (risk !== undefined && (typeof risk !== "number" || !Number.isFinite(risk) || risk < 0 || risk > 1)) throw new Error("invalid-risk");
    for (const field of ["loc", "locCeiling"] as const) {
      if (n[field] !== undefined && (typeof n[field] !== "number" || !Number.isInteger(n[field]) || n[field] < (field === "locCeiling" ? 1 : 0) || n[field] > 10_000_000)) throw new Error("invalid-file-metric");
    }
    return { id: n.id, path: n.path, name: n.name, kind: n.kind as GraphNodeData["kind"], riskScore: risk as number | undefined,
      lineno: typeof n.lineno === "number" ? n.lineno : null,
      community: typeof n.community === "string" ? n.community : null,
      description: typeof n.description === "string" ? n.description : null,
      testCoverage: typeof n.testCoverage === "number" ? n.testCoverage : null,
      ...(n.loc !== undefined ? { loc: n.loc as number } : {}),
      ...(n.locCeiling !== undefined ? { locCeiling: n.locCeiling as number } : {}),
      ...(typeof n.locCeilingSource === "string" ? { locCeilingSource: n.locCeilingSource } : {}) };
  });
  const edges: GraphEdgeData[] = payload.edges.map((raw: unknown) => {
    if (!raw || typeof raw !== "object") throw new Error("invalid-edge");
    const e = raw as Record<string, unknown>;
    if (typeof e.src !== "string" || typeof e.dst !== "string" || !ids.has(e.src) || !ids.has(e.dst) || !EDGE_KINDS.includes(e.kind as GraphEdgeData["kind"])) throw new Error("invalid-edge");
    return { src: e.src, dst: e.dst, kind: e.kind as GraphEdgeData["kind"], confidence: typeof e.confidence === "number" ? e.confidence : undefined };
  });
  const communities = Array.isArray(payload.communities) ? payload.communities.flatMap((item: unknown) => {
    if (!item || typeof item !== "object") return [];
    const c = item as Record<string, unknown>;
    return typeof c.id === "string" && typeof c.title === "string" ? [{ id: c.id, title: c.title, summary: typeof c.summary === "string" ? c.summary : undefined }] : [];
  }) : [];
  return { nodes, edges, communities, backend: typeof payload.backend === "string" ? payload.backend : undefined,
    builtAt: typeof payload.builtAt === "string" ? payload.builtAt : null, truncated: payload.truncated === true, building: payload.building === true };
}

export function parseRuntimeSubgraph(payload: Record<string, unknown>, root: string): GraphSubgraphExport {
  if (payload.available !== true || payload.ready !== true || payload.root !== root || typeof payload.truncated !== "boolean") throw new Error("invalid-subgraph");
  if (!Array.isArray(payload.nodes) || payload.nodes.length > 50) throw new Error("invalid-subgraph");
  const nodes = payload.nodes.map((row: unknown) => {
    if (!row || typeof row !== "object") throw new Error("invalid-subgraph");
    const node = row as Record<string, unknown>;
    return { ...node, riskScore: node.risk_score };
  });
  const parsed = parseGraphSnapshot({ ...payload, nodes });
  if (!parsed?.nodes.some((node) => node.id === root)) throw new Error("invalid-subgraph");
  return { format: "nexo.code_graph.subgraph", version: 1, root, nodes: parsed.nodes, edges: parsed.edges, truncated: payload.truncated };
}

export function parseRuntimeImpact(payload: Record<string, unknown>, path: string): RuntimeGraphImpact {
  if (payload.available !== true || payload.ready !== true || !payload.impact || typeof payload.impact !== "object") throw new Error("invalid-impact");
  const report = payload.impact as Record<string, unknown>;
  if (!Array.isArray(report.changed_paths) || report.changed_paths.length !== 1 || report.changed_paths[0] !== path || typeof report.recommendation !== "string" || typeof report.truncated !== "boolean") throw new Error("invalid-impact");
  const group = (field: string): { paths: string[]; count: number } => {
    const paths = report[field], count = report[`${field}_count`];
    if (!Array.isArray(paths) || paths.length > 20 || paths.some((item) => typeof item !== "string") || typeof count !== "number" || !Number.isInteger(count) || count < paths.length || count > 10_000_000) throw new Error("invalid-impact");
    return { paths, count };
  };
  return { dependents: group("direct_dependents"), risk: group("transitive_risk"), tests: group("affected_tests"), recommendation: report.recommendation, truncated: report.truncated };
}

export function parseRuntimeAnswer(payload: Record<string, unknown>, translate: (key: string, values?: Record<string, unknown>) => string): GraphAnswer {
  if (typeof payload.text !== "string" || payload.text.length > 5000) throw new Error("invalid-answer");
  const ids = payload.nodeIds ?? [];
  if (!Array.isArray(ids) || ids.length > 128 || ids.some((id) => typeof id !== "string" || id.length > 300)) throw new Error("invalid-answer");
  const values = payload.values && typeof payload.values === "object" && !Array.isArray(payload.values) ? payload.values as Record<string, unknown> : {};
  const text = (field: string) => {
    const value = values[field];
    if (typeof value !== "string" || value.length > 40_000) throw new Error("invalid-answer");
    return value;
  };
  const count = (field: string) => {
    const value = values[field];
    if (typeof value !== "number" || !Number.isInteger(value) || value < 0 || value > 10_000_000) throw new Error("invalid-answer");
    return value;
  };
  let answer = payload.text;
  switch (payload.kind) {
    case "impact": answer = translate("runtime.answerImpact", { path: text("path"), dependents: count("dependents"), risk: count("risk"), tests: count("tests") }); break;
    // Preguntas estructurales NEXO-4pb.10: dependencias salientes, tests y modulos mas conectados. `list` lo genera el runtime
    // (rutas relativas ya redactadas) y se valida como texto; los recuentos como enteros acotados.
    case "dependencies": { const total = count("dependencies"); answer = total === 0 ? translate("runtime.answerNoDependencies", { path: text("path") }) : translate("runtime.answerDependencies", { path: text("path"), count: total, list: text("list") }); break; }
    case "tests": { const total = count("tests"); answer = total === 0 ? translate("runtime.answerNoTests", { path: text("path") }) : translate("runtime.answerTests", { path: text("path"), count: total, list: text("list") }); break; }
    case "hubs": answer = translate("runtime.answerHubs", { list: text("list") }); break;
    case "path_found": answer = translate("runtime.answerPath", { from: text("from"), to: text("to"), steps: text("steps") }); break;
    case "path_missing": answer = translate("runtime.answerNoPath", { from: text("from"), to: text("to") }); break;
    case "node_missing": answer = translate("runtime.answerMissing"); break;
    case "unavailable": answer = translate("runtime.disabled"); break;
    case "matches": answer = translate("runtime.answerMatches", { nodes: ids.join(", ") }); break;
    case "retrieval": {
      if (!Array.isArray(payload.sections) || payload.sections.length > 3) throw new Error("invalid-answer");
      const sections = payload.sections.map((item: unknown) => {
        if (!item || typeof item !== "object") throw new Error("invalid-answer");
        const section = item as Record<string, unknown>;
        if (typeof section.title !== "string" || section.title.length > 160 || typeof section.summary !== "string" || section.summary.length > 600) throw new Error("invalid-answer");
        return `${section.title}: ${section.summary}`;
      });
      answer = `${translate("runtime.answerRetrieval")}\n${sections.join("\n")}`; break;
    }
    case undefined: break; // older code_graph peers still provide plain text
    default: throw new Error("invalid-answer");
  }
  return { text: answer, nodeIds: ids, source: "runtime", ...(typeof payload.usesModel === "boolean" ? { usesModel: payload.usesModel } : {}), truncated: payload.truncated === true };
}
