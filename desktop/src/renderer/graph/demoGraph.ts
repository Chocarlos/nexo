// DATOS DE DEMOSTRACION del Grafo de codigo. Solo los importa `__mock.tsx` y los tests:
// la pantalla real nunca los usa. El primer grafo reproduce el del board
// (board «Grafo» de la dirección visual v1); el generador sintetico sirve para probar
// rendimiento con miles de nodos.
import type { GraphCommunity, GraphEdgeData, GraphNodeData, GraphSnapshot } from "./model";

export const DEMO_COMMUNITIES: readonly GraphCommunity[] = [
  { id: "run", title: "Runtime", color: "#5b8def", summary: "Ciclo de vida de los jobs, cola y aprobaciones." },
  { id: "bri", title: "Bridge", color: "#9a7cf0", summary: "Contrato NDJSON con el Desktop." },
  { id: "mod", title: "Modelos", color: "#2fb3a3", summary: "Llamadas a modelos y selección." },
  { id: "rec", title: "Recuperación", color: "#d9a23a", summary: "Inventario, grafo y selección de contexto." },
  { id: "seg", title: "Seguridad", color: "#e07a5f", summary: "Política de riesgo, grants y redacción." },
  { id: "val", title: "Validación", color: "#58b56d", summary: "Parches, validación y reparación." },
  { id: "int", title: "Interfaces", color: "#8a9bb5", summary: "TUI, CLI, HTTP y MCP." },
  { id: "tst", title: "Tests", color: "#8d8d87", summary: "Pruebas del runtime." },
];

type Row = [id: string, label: string, path: string, community: string, x: number, y: number, loc: number, ceil: number, risk: number, desc: string];

const ROWS: readonly Row[] = [
  ["multiplexer", "multiplexer.py", "nexo/bridge/multiplexer.py", "bri", 26, 9, 1815, 1880, 0.5, "Reparte las peticiones del Desktop entre conversaciones."],
  ["session", "session.py", "nexo/bridge/session.py", "bri", 40, 15, 2021, 2120, 0.8, "Sesión NDJSON con el Desktop: turnos, aprobaciones y eventos."],
  ["protocol", "protocol.py", "nexo/bridge/protocol.py", "bri", 55, 7, 410, 0, 0.2, "Contrato del bridge: núcleo exacto y features opcionales."],
  ["t_life", "tests/lifecycle", "tests/test_lifecycle_hardening.py", "tst", 76, 11, 0, 0, 0.1, "Tests de robustez del ciclo de vida."],
  ["t_cancel", "tests/cancel", "tests/test_cancel_requests.py", "tst", 89, 21, 0, 0, 0.1, "Cancelación cooperativa."],
  ["code_graph", "code_graph.py", "nexo/code_graph.py", "rec", 12, 15, 1340, 0, 0.5, "Graph layer: índice derivado del inventario; impacto y subgrafos."],
  ["graphrag", "graphrag.py", "nexo/graphrag.py", "rec", 10, 29, 287, 0, 0.2, "Recuperación de contexto guiada por el grafo."],
  ["retrieval", "retrieval.py", "nexo/retrieval.py", "rec", 21, 39, 512, 0, 0.5, "Elige qué fragmentos de código entran al prompt."],
  ["inventory", "inventory.py", "nexo/inventory.py", "rec", 8, 49, 690, 0, 0.5, "Inventario estructural del proyecto."],
  ["scheduler", "scheduler.py", "nexo/runtime/scheduler.py", "run", 40, 31, 260, 0, 0.5, "Elige el siguiente job por prioridad."],
  ["approvals", "approvals.py", "nexo/runtime/approvals.py", "run", 58, 29, 540, 0, 0.8, "Pausa acciones sensibles y aplica la política de aprobación."],
  ["lifecycle", "lifecycle.py", "nexo/runtime/lifecycle.py", "run", 48, 48, 978, 980, 0.8, "Tick, cola y estados de los jobs persistentes."],
  ["planner", "job_planner.py", "nexo/job_planner.py", "run", 30, 51, 430, 0, 0.5, "Planifica la misión con el modelo."],
  ["decider", "job_decider.py", "nexo/job_decider.py", "run", 67, 43, 380, 0, 0.5, "Decide el siguiente paso reactivo."],
  ["storage", "storage.py", "nexo/runtime/storage.py", "run", 38, 63, 610, 0, 0.5, "Persistencia atómica de jobs y eventos."],
  ["execution", "execution.py", "nexo/runtime/execution.py", "run", 58, 61, 828, 831, 0.8, "Ejecuta acciones con presupuesto y aprobaciones."],
  ["caller", "model_caller.py", "nexo/model_caller.py", "mod", 81, 34, 2633, 2760, 0.8, "Llama a los modelos: presupuesto, fallback y egreso a la nube."],
  ["base", "base.py", "nexo/llm_providers/base.py", "mod", 91, 47, 340, 0, 0.5, "Contrato común de proveedores."],
  ["selection", "model_selection.py", "nexo/model_selection.py", "mod", 85, 58, 470, 0, 0.5, "Selección auto o manual de modelo."],
  ["grants", "approval_grants.py", "nexo/approval_grants.py", "seg", 74, 24, 300, 0, 0.8, "Grants de un solo uso ligados al digest de la acción."],
  ["risk", "risk_policy.py", "nexo/risk_policy.py", "seg", 79, 70, 360, 0, 0.8, "Clasifica cada acción por clase de riesgo."],
  ["shell", "shell_runner.py", "nexo/shell_runner.py", "seg", 84, 83, 1060, 0, 0.8, "Ejecuta comandos con allowlist y aislamiento."],
  ["redaction", "redaction.py", "nexo/redaction.py", "seg", 93, 92, 220, 0, 0.5, "Redacta secretos en logs y reportes."],
  ["patcher", "patcher.py", "nexo/patcher.py", "val", 61, 76, 900, 0, 0.8, "Aplica parches con snapshot y punto de restauración."],
  ["validator", "validator.py", "nexo/validator.py", "val", 46, 83, 640, 0, 0.5, "Valida la respuesta y los parches."],
  ["runner", "runner.py", "nexo/test_runner/runner.py", "val", 32, 91, 410, 0, 0.5, "Ejecuta los tests relevantes."],
  ["repair", "repair_loop.py", "nexo/repair_loop.py", "val", 61, 92, 350, 0, 0.5, "Repara tras un fallo de validación."],
  ["tui", "terminal_face_app.py", "nexo/terminal_face_app.py", "int", 18, 63, 3100, 0, 0.5, "Cara terminal con Textual."],
  ["cli", "cli.py", "nexo/cli.py", "int", 9, 74, 812, 0, 0.5, "CLI nexo: comandos, doctor, daemon y bridge."],
  ["http", "http_server.py", "nexo/http_server.py", "int", 22, 80, 700, 0, 0.8, "API HTTP local y Console."],
  ["mcp", "mcp_server.py", "nexo/mcp_server.py", "int", 9, 90, 520, 0, 0.8, "Servidor MCP stdio para editores."],
];

const IMPORTS: ReadonlyArray<[string, string]> = [
  ["multiplexer", "session"], ["session", "protocol"], ["session", "lifecycle"], ["http", "lifecycle"], ["cli", "http"], ["cli", "lifecycle"],
  ["tui", "lifecycle"], ["mcp", "grants"], ["lifecycle", "scheduler"], ["lifecycle", "approvals"], ["lifecycle", "storage"], ["lifecycle", "execution"],
  ["lifecycle", "planner"], ["lifecycle", "decider"], ["approvals", "grants"], ["planner", "retrieval"], ["planner", "caller"], ["decider", "caller"],
  ["caller", "base"], ["caller", "selection"], ["retrieval", "graphrag"], ["graphrag", "code_graph"], ["code_graph", "inventory"], ["retrieval", "inventory"],
  ["execution", "patcher"], ["execution", "shell"], ["execution", "risk"], ["shell", "redaction"], ["patcher", "validator"], ["validator", "runner"],
  ["repair", "validator"], ["repair", "patcher"],
];
/** Fuente -> test que la cubre (tested_by). */
const TESTED_BY: ReadonlyArray<[string, string]> = [["lifecycle", "t_life"], ["lifecycle", "t_cancel"], ["approvals", "t_cancel"]];

export function makeDemoSnapshot(): GraphSnapshot {
  const idOf = new Map(ROWS.map((row) => [row[0], row[2]] as const));
  const nodes: GraphNodeData[] = ROWS.map(([, label, path, community, x, y, loc, ceil, risk, desc]) => ({
    id: path,
    kind: community === "tst" ? "test" : "module",
    path,
    name: label,
    riskScore: risk,
    community,
    loc: loc || null,
    locCeiling: ceil || null,
    description: desc,
    x,
    y,
  }));
  const edges: GraphEdgeData[] = [
    ...IMPORTS.map(([a, b]) => ({ src: idOf.get(a) as string, dst: idOf.get(b) as string, kind: "imports" as const, confidence: 1 })),
    ...TESTED_BY.map(([a, b]) => ({ src: idOf.get(a) as string, dst: idOf.get(b) as string, kind: "tested_by" as const, confidence: 1 })),
  ];
  return { nodes, edges, communities: DEMO_COMMUNITIES, backend: "networkx", contract: "1.0", truncated: false, builtAt: new Date().toISOString(), branch: "pruebas", project: "Nexo" };
}

/** Demo con simbolos (clases/funciones) para probar los niveles Clases y Funciones. */
export function makeDemoSnapshotWithSymbols(): GraphSnapshot {
  const base = makeDemoSnapshot();
  const life = "nexo/runtime/lifecycle.py";
  const sched = "nexo/runtime/scheduler.py";
  const exec = "nexo/runtime/execution.py";
  const sym = (path: string, name: string, kind: "class" | "function" | "method", community: string): GraphNodeData => ({
    id: kind === "method" ? `${path}::${name}` : `${path}::${name}`, kind, path, name, community, riskScore: 0.4,
  });
  const extra = [
    sym(life, "LifecycleManager", "class", "run"), sym(life, "LifecycleManager.tick", "method", "run"), sym(life, "start_job", "function", "run"),
    sym(sched, "Scheduler", "class", "run"), sym(sched, "Scheduler.next_job", "method", "run"),
    sym(exec, "run_action", "function", "run"), sym(exec, "ActionRunner", "class", "run"),
  ];
  const edge = (src: string, dst: string, kind: GraphEdgeData["kind"], confidence = 0.7): GraphEdgeData => ({ src, dst, kind, confidence });
  return {
    ...base,
    nodes: [...base.nodes.map((node) => ({ ...node, x: undefined, y: undefined })), ...extra],
    edges: [
      ...base.edges,
      edge(`${life}::LifecycleManager.tick`, `${sched}::Scheduler.next_job`, "calls"),
      edge(`${life}::LifecycleManager.tick`, `${exec}::run_action`, "calls"),
      edge(`${life}::start_job`, `${life}::LifecycleManager.tick`, "calls"),
      edge(`${exec}::ActionRunner`, `${life}::LifecycleManager`, "inherits", 1),
    ],
  };
}

/** Grafo sintetico determinista de `count` modulos, con comunidades y aristas dispersas. */
export function makeSyntheticSnapshot(count: number, seed = 7): GraphSnapshot {
  let state = seed >>> 0 || 1;
  const rand = () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
  const communityCount = Math.max(2, Math.min(12, Math.round(Math.sqrt(count) / 4)));
  const communities: GraphCommunity[] = Array.from({ length: communityCount }, (_, i) => ({ id: `c${i}`, title: `Comunidad ${i + 1}` }));
  const nodes: GraphNodeData[] = Array.from({ length: count }, (_, i) => ({
    id: `pkg${i % communityCount}/mod${i}.py`,
    kind: i % 11 === 0 ? ("test" as const) : ("module" as const),
    path: `pkg${i % communityCount}/mod${i}.py`,
    name: `mod${i}.py`,
    community: `c${i % communityCount}`,
    riskScore: rand(),
  }));
  const edges: GraphEdgeData[] = [];
  for (let i = 1; i < count; i++) {
    const links = 1 + Math.floor(rand() * 3);
    for (let l = 0; l < links; l++) {
      const j = Math.floor(rand() * i);
      if (nodes[i].kind === "test") edges.push({ src: nodes[j].id, dst: nodes[i].id, kind: "tested_by", confidence: 1 });
      else if (nodes[j].kind !== "test") edges.push({ src: nodes[i].id, dst: nodes[j].id, kind: "imports", confidence: 1 });
    }
  }
  return { nodes, edges, communities, backend: "dict", contract: "1.0", truncated: false };
}
