import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { parseGraphSnapshot, parseRuntimeAnswer, parseRuntimeImpact, parseRuntimeSubgraph } from "../renderer/graph/runtimeGraph";
import { GRAPH_MAX_COMMUNITIES, GRAPH_MAX_EDGES, GRAPH_MAX_NODES, normalizeBridgeEvent } from "./ndjson";

// Cadena completa Python -> proceso principal -> renderer. docs/contracts/graph-wire-samples.json lo generan los
// handlers REALES (tests/test_graph_wire_samples.py). Antes cada lado se probaba con sus propios fixtures y nadie
// vio que el proceso principal borraba `path` de los nodos y los arrays de mas de 256 elementos: con un proyecto
// real la pantalla del grafo no recibia ni un nodo (QA de NEXO-4pb.10 sobre el propio repositorio).
type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const samples = JSON.parse(readFileSync(resolve(process.cwd(), "../docs/contracts/graph-wire-samples.json"), "utf8")) as Json;
const normalize = (event: unknown): Json | null => normalizeBridgeEvent(event, false, false, false, true) as unknown as Json | null;
const translate = (key: string, values?: Record<string, unknown>) => `${key}${values ? JSON.stringify(values) : ""}`;

describe("muestras reales: handlers de Python -> proceso principal -> parsers del renderer", () => {
  it("el snapshot conserva nodos con path, aristas y comunidades, y el renderer lo acepta", () => {
    const event = normalize(samples["graph.snapshot"])!;
    expect(event).not.toBeNull();
    const snapshot = event.snapshot;
    const raw = samples["graph.snapshot"].snapshot as Json;
    expect(snapshot.nodes).toHaveLength(raw.nodes.length);
    expect(snapshot.edges).toHaveLength(raw.edges.length);
    expect(snapshot.communities).toHaveLength(raw.communities.length);
    expect(snapshot.nodes.every((node: Json) => typeof node.path === "string" && node.path.length > 0)).toBe(true);
    expect(snapshot.nodes[0]).toMatchObject({ id: "a.py", kind: "module", path: "a.py", name: "a.py", riskScore: 0 });
    const graph = parseGraphSnapshot(snapshot)!;
    expect(graph.nodes).toHaveLength(raw.nodes.length);
    expect(graph.edges.length).toBe(raw.edges.length);
    expect(graph.nodes.find((node) => node.id === "a.py")?.path).toBe("a.py");
  });

  it("el impacto conserva changed_paths y el renderer calcula las listas", () => {
    const event = normalize(samples["graph.impact.result"])!;
    expect(event.impact.impact.changed_paths).toEqual(["dependency.py"]);
    const impact = parseRuntimeImpact(event.impact, "dependency.py");
    expect(impact.dependents).toEqual({ paths: ["a.py", "b.py"], count: 2 });
    expect(impact.tests.count).toBe(0);
  });

  it("el subgrafo conserva los path de sus nodos y el renderer encuentra la raiz", () => {
    const event = normalize(samples["graph.subgraph.result"])!;
    expect(event.subgraph.nodes.every((node: Json) => typeof node.path === "string")).toBe(true);
    const sub = parseRuntimeSubgraph(event.subgraph, "a.py");
    expect(sub.nodes.some((node) => node.id === "a.py")).toBe(true);
  });

  it.each(Object.keys(samples["graph.answers"]))("la respuesta %s sobrevive al proceso principal y el renderer la traduce", (kind) => {
    const event = normalize(samples["graph.answers"][kind])!;
    expect(event, kind).not.toBeNull();
    expect(event.answer.kind).toBe(kind);
    expect(event.answer.values).toEqual(samples["graph.answers"][kind].answer.values);
    const answer = parseRuntimeAnswer(event.answer, translate);
    expect(answer.source).toBe("runtime");
    expect(answer.usesModel).toBe(false);
    const expected: Record<string, string> = {
      impact: 'runtime.answerImpact{"path":"dependency.py","dependents":2,"risk":0,"tests":0}',
      dependencies: 'runtime.answerDependencies{"path":"a.py","count":2,"list":"dependency.py, helper.py"}',
      tests: 'runtime.answerTests{"path":"a.py","count":1,"list":"tests/test_a.py"}',
      hubs: 'runtime.answerHubs{"list":"a.py (4), b.py (2), dependency.py (2), helper.py (1)"}',
      path_found: 'runtime.answerPath{"from":"b.py","to":"dependency.py","steps":"b.py -> dependency.py"}',
      node_missing: "runtime.answerMissing",
    };
    expect(answer.text).toBe(expected[kind]);
  });
});

describe("escala de un proyecto real", () => {
  const node = (index: number) => ({ id: `nexo/mod_${index}.py`, kind: "module", name: `mod_${index}.py`, path: `nexo/mod_${index}.py`, lineno: 1, loc: 100 + index, riskScore: 0.1, risk_score: 0.1, testCoverage: null, description: null, community: `community-${index % 99}` });
  const bigSnapshot = (nodes: number, edges: number, communities = 99) => ({
    type: "graph.snapshot", id: "req", conversation_id: "a",
    snapshot: {
      available: true, ready: true, truncated: true, exportTruncated: true, building: false, build_aborted: false, backend: "NetworkXBackend", builtAt: "2026-01-01T00:00:00Z",
      node_count: 14_608, edge_count: 20_721, files_tracked: 817,
      nodes: Array.from({ length: nodes }, (_, i) => node(i)),
      edges: Array.from({ length: edges }, (_, i) => ({ src: `nexo/mod_${i % nodes}.py`, dst: `nexo/mod_${(i * 7 + 1) % nodes}.py`, kind: "calls", confidence: 1 })),
      communities: Array.from({ length: communities }, (_, i) => ({ id: `community-${i}`, title: `Comunidad ${i + 1}`, source: "graph" })),
    },
  });

  it("2000 nodos, 8000 aristas y 99 comunidades llegan completos y el renderer los acepta", () => {
    const started = performance.now();
    const event = normalize(bigSnapshot(GRAPH_MAX_NODES, GRAPH_MAX_EDGES))!;
    expect(event).not.toBeNull();
    expect(event.snapshot.nodes).toHaveLength(GRAPH_MAX_NODES);
    expect(event.snapshot.edges).toHaveLength(GRAPH_MAX_EDGES);
    expect(event.snapshot.communities).toHaveLength(99);
    expect(event.snapshot.nodes[1999].path).toBe("nexo/mod_1999.py");
    expect(event.snapshot.node_count).toBe(14_608);
    expect(parseGraphSnapshot(event.snapshot)!.nodes).toHaveLength(GRAPH_MAX_NODES);
    expect(performance.now() - started).toBeLessThan(5_000);
  });

  it("un array por encima del tope invalida el evento entero (falla cerrado)", () => {
    expect(normalize(bigSnapshot(GRAPH_MAX_NODES + 1, 10))).toBeNull();
    expect(normalize(bigSnapshot(10, GRAPH_MAX_EDGES + 1))).toBeNull();
    expect(normalize(bigSnapshot(10, 10, GRAPH_MAX_COMMUNITIES + 1))).toBeNull();
    expect(normalize(bigSnapshot(GRAPH_MAX_NODES, GRAPH_MAX_EDGES, GRAPH_MAX_COMMUNITIES))).not.toBeNull();
  });

  it("el limite generico de 256 elementos sigue vigente para cualquier otra clave", () => {
    const event = bigSnapshot(3, 2) as Json;
    event.snapshot.extra_list = Array.from({ length: 300 }, (_, i) => `x${i}`);
    event.snapshot.short_list = ["a", "b"];
    const parsed = normalize(event)!;
    expect(parsed.snapshot.extra_list).toBeUndefined();
    expect(parsed.snapshot.short_list).toEqual(["a", "b"]);
  });
});

describe("seguridad: solo rutas RELATIVAS al proyecto", () => {
  const snapshot = (nodes: unknown[]) => ({ type: "graph.snapshot", id: "req", conversation_id: "a", snapshot: { available: true, ready: true, nodes, edges: [], communities: [] } });
  const base = { id: "a.py", kind: "module", name: "a.py", lineno: 1 };

  it.each([
    "/etc/passwd", "\\\\servidor\\recurso", "C:\\Users\\persona\\a.py", "D:/proyecto/a.py", "../secreto.py", "a/../../b.py", "..\\x.py",
    "~/clave", "file:///etc/hosts", "https://example.com/a.py", "", "a\u0000b.py", "ancho\u200bcero.py", "x".repeat(1_025),
  ])("un path no relativo (%j) se descarta del nodo", (path) => {
    const event = normalize(snapshot([{ ...base, path }]))!;
    expect(event.snapshot.nodes).toHaveLength(1);
    expect("path" in event.snapshot.nodes[0]).toBe(false);
    expect(event.snapshot.nodes[0].id).toBe("a.py");
  });

  it.each(["a.py", "nexo/bridge/multiplexer.py", "desktop/src/main/ndjson.ts", "tests/test_a.py", "docs/guia v2/leeme.md", "a..b.py", ".gitignore"])(
    "una ruta relativa valida (%j) se conserva", (path) => {
      expect(normalize(snapshot([{ ...base, path }]))!.snapshot.nodes[0].path).toBe(path);
    });

  it("solo la clave path se libera: el resto de claves de ruta, secretos y prototipos siguen descartados", () => {
    const event = normalize(snapshot([{
      ...base, path: "a.py", source_path: "x", file_path: "y", directory: "d", uri: "u", token: "t", api_key: "k", password: "p",
      __proto__: { polluted: true }, constructor: "c", nested: { path: "no.py", ok: 1 }, description: "texto /etc/passwd peligroso", ok: "visible",
    }]))!;
    const out = event.snapshot.nodes[0];
    expect(out.path).toBe("a.py");
    for (const key of ["source_path", "file_path", "directory", "uri", "token", "api_key", "password", "constructor"]) expect(Object.hasOwn(out, key), key).toBe(false);
    expect(out.nested).toEqual({ ok: 1 });
    expect(out.description).toBeUndefined();
    expect(out.ok).toBe("visible");
    expect(({} as Json).polluted).toBeUndefined();
  });

  it("los elementos que no son objetos se descartan sin invalidar el resto", () => {
    const event = normalize(snapshot([{ ...base, path: "a.py" }, null, "texto", 7, ["x"], { ...base, id: "b.py", name: "b.py", path: "b.py" }]))!;
    expect(event.snapshot.nodes.map((n: Json) => n.id)).toEqual(["a.py", "b.py"]);
  });

  it("changed_paths solo conserva rutas relativas validas y como maximo 20", () => {
    const impact = (changed: unknown) => ({ type: "graph.impact.result", id: "req", conversation_id: "a", impact: { available: true, ready: true, impact: { changed_paths: changed, recommendation: "r", truncated: false, direct_dependents: ["a.py"], direct_dependents_count: 1 } } });
    expect(normalize(impact(["a.py", "b/c.py"]))!.impact.impact.changed_paths).toEqual(["a.py", "b/c.py"]);
    expect("changed_paths" in normalize(impact(["a.py", "/etc/passwd"]))!.impact.impact).toBe(false);
    expect("changed_paths" in normalize(impact(["../x.py"]))!.impact.impact).toBe(false);
    expect("changed_paths" in normalize(impact(Array.from({ length: 21 }, (_, i) => `f${i}.py`)))!.impact.impact).toBe(false);
    expect("changed_paths" in normalize(impact("a.py"))!.impact.impact).toBe(false);
    expect(normalize(impact(["a.py"]))!.impact.impact.direct_dependents).toEqual(["a.py"]);
  });

  it("values.path de una respuesta exige ruta relativa valida; el resto de values sigue el saneado normal", () => {
    const answer = (values: unknown) => ({ type: "graph.answer", id: "req", conversation_id: "a", answer: { kind: "impact", text: "t", nodeIds: [], values, usesModel: false } });
    expect(normalize(answer({ path: "a.py", dependents: 2 }))!.answer.values).toEqual({ path: "a.py", dependents: 2 });
    expect(normalize(answer({ path: "/etc/passwd", dependents: 2 }))!.answer.values).toEqual({ dependents: 2 });
    expect(normalize(answer({ path: "a.py", token: "x", list: "a.py, b.py" }))!.answer.values).toEqual({ path: "a.py", list: "a.py, b.py" });
  });

  it("sin la feature code_graph o con ids invalidos el evento se rechaza como antes", () => {
    const event = snapshot([{ ...base, path: "a.py" }]);
    expect(normalizeBridgeEvent(event)).toBeNull();
    expect(normalize({ ...event, id: undefined })).toBeNull();
    expect(normalize({ ...event, conversation_id: "" })).toBeNull();
  });
});
