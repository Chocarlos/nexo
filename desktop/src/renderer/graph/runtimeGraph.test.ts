import { describe, expect, it } from "vitest";
import { parseGraphSnapshot, parseRuntimeAnswer, parseRuntimeImpact, parseRuntimeSubgraph } from "./runtimeGraph";

const node = { id: "a.py", path: "a.py", name: "a", kind: "module", riskScore: 0.4 };
describe("snapshot real del grafo", () => {
  it("formatea hechos tipados y rechaza conteos inventados o referencias sin limites", () => {
    const data = { kind: "impact", text: "runtime fallback", values: { path: "a.py", dependents: 3, risk: 1, tests: 2 }, nodeIds: ["a.py"], usesModel: false, truncated: true };
    const translate = (key: string, values?: Record<string, unknown>) => `${key}:${JSON.stringify(values)}`;
    const result = parseRuntimeAnswer(data, translate);
    expect(result).toMatchObject({ usesModel: false, truncated: true, source: "runtime" });
    expect(result.text).toContain('"dependents":3');
    expect(() => parseRuntimeAnswer({ ...data, values: { ...data.values, tests: -1 } }, translate)).toThrow();
    expect(() => parseRuntimeAnswer({ ...data, nodeIds: Array(129).fill("a.py") }, translate)).toThrow();
    expect(() => parseRuntimeAnswer({ ...data, kind: "invented" }, translate)).toThrow();
    expect(parseRuntimeAnswer({ text: "older peer", nodeIds: [] }, translate).text).toBe("older peer");
  });
  it("no atribuye un impacto ajeno ni inventa conteos faltantes", () => {
    const report = { changed_paths: ["a.py"], direct_dependents: ["b.py"], direct_dependents_count: 27,
      transitive_risk: [], transitive_risk_count: 0, affected_tests: [], affected_tests_count: 0, recommendation: "Revisar", truncated: false };
    const payload = { available: true, ready: true, impact: report };
    expect(parseRuntimeImpact(payload, "a.py").dependents).toEqual({ paths: ["b.py"], count: 27 });
    expect(() => parseRuntimeImpact(payload, "b.py")).toThrow();
    expect(() => parseRuntimeImpact({ ...payload, impact: { ...report, direct_dependents_count: 0 } }, "a.py")).toThrow();
    expect(() => parseRuntimeImpact({ ...payload, ready: false }, "a.py")).toThrow();
  });
  it("conserva el recorte y el riesgo wire de un subgrafo real", () => {
    const payload = { available: true, ready: true, root: "a.py", nodes: [{ ...node, riskScore: undefined, risk_score: 0.7 }], edges: [], truncated: true };
    const sub = parseRuntimeSubgraph(payload, "a.py");
    expect(sub.truncated).toBe(true);
    expect(sub.nodes[0].riskScore).toBe(0.7);
    expect(() => parseRuntimeSubgraph(payload, "other.py")).toThrow();
    expect(() => parseRuntimeSubgraph({ ...payload, ready: false }, "a.py")).toThrow();
    expect(() => parseRuntimeSubgraph({ ...payload, truncated: undefined }, "a.py")).toThrow();
    expect(() => parseRuntimeSubgraph({ ...payload, nodes: [] }, "a.py")).toThrow();
  });
  it("propaga solo metricas numericas medidas y su fuente", () => {
    const result = parseGraphSnapshot({ nodes: [{ ...node, loc: 12, locCeiling: 20, locCeilingSource: "declared" }], edges: [] });
    expect(result?.nodes[0]).toMatchObject({ loc: 12, locCeiling: 20, locCeilingSource: "declared" });
    expect(() => parseGraphSnapshot({ nodes: [{ ...node, loc: -1 }], edges: [] })).toThrow("invalid-file-metric");
    expect(() => parseGraphSnapshot({ nodes: [{ ...node, locCeiling: true }], edges: [] })).toThrow("invalid-file-metric");
  });
  it("conserva riesgo y truncacion del runtime sin inventar cobertura ni techo", () => {
    const result = parseGraphSnapshot({ ready: true, nodes: [node], edges: [], truncated: true });
    expect(result?.truncated).toBe(true);
    expect(result?.nodes[0].riskScore).toBe(0.4);
    expect(result?.nodes[0].locCeiling).toBeUndefined();
    expect(result?.nodes[0].testCoverage).toBeNull();
  });
  it.each([
    { nodes: [node, node], edges: [] },
    { nodes: [node], edges: [{ src: "a.py", dst: "foreign", kind: "imports" }] },
    { nodes: [{ ...node, riskScore: NaN }], edges: [] },
    { nodes: [{ ...node, kind: "invented" }], edges: [] },
  ])("rechaza snapshot invalido", (payload) => {
    expect(() => parseGraphSnapshot(payload)).toThrow();
  });
  it("no presenta ausencia de grafo como grafo vacio certificado", () => {
    expect(parseGraphSnapshot({ available: false })).toBeNull();
    expect(parseGraphSnapshot({ ready: false })).toBeNull();
    expect(parseGraphSnapshot({ ready: false, builtAt: "2026-10-16", nodes: [], edges: [] })?.nodes).toEqual([]);
  });
});
