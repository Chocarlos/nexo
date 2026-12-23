import { describe, expect, it } from "vitest";
import type { GraphNodeData } from "./model";
import { boundsOf, boundsOfNodes, centerOn, clampZoom, computeLayout, fitViewport, MAX_ZOOM, MIN_ZOOM, panBy, pillWidth, SpatialGrid, toWorld, zoomAt } from "./layout";

const node = (id: string, over: Partial<GraphNodeData> = {}): GraphNodeData => ({ id, kind: "module", path: id, name: id, ...over });

describe("computeLayout", () => {
  function expectSeparatePills(nodes: readonly GraphNodeData[]) {
    const positions = computeLayout(nodes);
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = positions.get(nodes[i].id)!;
        const b = positions.get(nodes[j].id)!;
        const horizontalGap = Math.abs(a.x - b.x) - (pillWidth(nodes[i].name) + pillWidth(nodes[j].name)) / 2;
        const verticalGap = Math.abs(a.y - b.y) - 26;
        expect(Math.max(horizontalGap, verticalGap), `${nodes[i].id} / ${nodes[j].id}`).toBeGreaterThanOrEqual(10);
      }
    }
  }

  it("separa las pastillas completas del grafo real de tres archivos", () => {
    expectSeparatePills([node("consumer.py"), node("greeting.py"), node("test_greeting.py", { kind: "test" })]);
  });

  it("separa nombres largos, comunidades y nodos test hasta el limite SVG", () => {
    const nodes = Array.from({ length: 300 }, (_, i) => node(`module_${i}`, {
      name: `extremely_long_module_name_${i}_with_suffix.py`,
      community: `community_${i % 13}`,
      kind: i % 5 === 0 ? "test" : "module",
    }));
    expectSeparatePills(nodes);
    const a = computeLayout(nodes);
    const b = computeLayout([...nodes].reverse());
    for (const n of nodes) expect(a.get(n.id)).toEqual(b.get(n.id));
  });

  it("separa tambien un grafo con una comunidad por nodo", () => {
    expectSeparatePills(Array.from({ length: 80 }, (_, i) => node(`long_module_${i}.py`, { community: `c${i}` })));
  });

  it("es determinista y devuelve una posicion finita para cada nodo", () => {
    const nodes = Array.from({ length: 200 }, (_, i) => node(`m${i}.py`, { community: `c${i % 5}` }));
    const a = computeLayout(nodes);
    const b = computeLayout([...nodes].reverse());
    expect(a.size).toBe(200);
    for (const n of nodes) {
      const p = a.get(n.id)!;
      expect(Number.isFinite(p.x) && Number.isFinite(p.y)).toBe(true);
      expect(b.get(n.id)).toEqual(p);
    }
  });

  it("no apila nodos: distancia minima entre vecinos del mismo grupo", () => {
    const nodes = Array.from({ length: 120 }, (_, i) => node(`n${i}`, { community: "uno" }));
    const layout = computeLayout(nodes, { spacing: 20 });
    const pts = [...layout.values()];
    let min = Infinity;
    for (let i = 0; i < pts.length; i++) for (let j = i + 1; j < pts.length; j++) min = Math.min(min, Math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y));
    expect(min).toBeGreaterThan(4);
  });

  it("separa las comunidades en el espacio", () => {
    const nodes = [...Array.from({ length: 30 }, (_, i) => node(`a${i}`, { community: "A" })), ...Array.from({ length: 30 }, (_, i) => node(`b${i}`, { community: "B" }))];
    const layout = computeLayout(nodes);
    const centroid = (prefix: string) => {
      const pts = nodes.filter((n) => n.id.startsWith(prefix)).map((n) => layout.get(n.id)!);
      return { x: pts.reduce((s, p) => s + p.x, 0) / pts.length, y: pts.reduce((s, p) => s + p.y, 0) / pts.length };
    };
    const a = centroid("a");
    const b = centroid("b");
    expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(100);
  });

  it("respeta posiciones 0..100 si todos los nodos las traen", () => {
    const layout = computeLayout([node("a", { x: 0, y: 0 }), node("b", { x: 100, y: 100 })]);
    expect(layout.get("a")).toEqual({ x: 0, y: 0 });
    expect(layout.get("b")!.x).toBeGreaterThanOrEqual(1000);
  });

  it("coloca 20 000 nodos en tiempo razonable", () => {
    const nodes = Array.from({ length: 20_000 }, (_, i) => node(`f${i}`, { community: `c${i % 40}` }));
    // Mejor de 3 pasadas: una pausa de GC o un runner de CI cargado no tumba el test, pero un
    // layout cuadratico (20 000^2) seguiria tardando decenas de segundos en TODAS y fallaria.
    let best = Infinity;
    for (let run = 0; run < 3; run += 1) {
      const start = performance.now();
      const layout = computeLayout(nodes);
      best = Math.min(best, performance.now() - start);
      expect(layout.size).toBe(20_000);
    }
    expect(best).toBeLessThan(2500);
  });

  it("devuelve un mapa vacio sin nodos", () => {
    expect(computeLayout([]).size).toBe(0);
  });
});

describe("viewport", () => {
  it("encuadra los extremos de pastillas largas sin cortar etiquetas", () => {
    const nodes = [node("a", { name: "a_very_long_module_file_name_that_is_truncated.py" }), node("b")];
    const positions = new Map([["a", { x: 0, y: 0 }], ["b", { x: 1000, y: 60 }]]);
    const bounds = boundsOfNodes(nodes, positions, true)!;
    expect(bounds.minX).toBe(-pillWidth(nodes[0].name) / 2);
    expect(bounds.minY).toBe(-13);
    expect(bounds.maxX).toBe(1000 + pillWidth("b") / 2);
    const vp = fitViewport(bounds, 800, 520, 70);
    for (const n of nodes) {
      const p = positions.get(n.id)!;
      expect((p.x - pillWidth(n.name) / 2) * vp.k + vp.x).toBeGreaterThanOrEqual(69.99);
      expect((p.x + pillWidth(n.name) / 2) * vp.k + vp.x).toBeLessThanOrEqual(730.01);
      expect((p.y - 13) * vp.k + vp.y).toBeGreaterThanOrEqual(69.99);
      expect((p.y + 13) * vp.k + vp.y).toBeLessThanOrEqual(450.01);
    }
    expect(boundsOfNodes(nodes, positions, false)).toEqual({ minX: 0, minY: 0, maxX: 1000, maxY: 60 });
    expect(boundsOfNodes(nodes, new Map(), true)).toBeNull();
  });

  it("fitViewport encuadra los limites dentro del lienzo", () => {
    const vp = fitViewport({ minX: 0, minY: 0, maxX: 1000, maxY: 500 }, 800, 600);
    const toScreenX = (x: number) => x * vp.k + vp.x;
    expect(toScreenX(0)).toBeGreaterThanOrEqual(0);
    expect(toScreenX(1000)).toBeLessThanOrEqual(800);
    expect(fitViewport(null, 800, 600)).toEqual({ x: 0, y: 0, k: 1 });
  });

  it("zoomAt mantiene fijo el punto bajo el cursor y respeta los limites", () => {
    const vp = { x: 30, y: 20, k: 1 };
    const before = toWorld(vp, 200, 150);
    const zoomed = zoomAt(vp, 2, 200, 150);
    const after = toWorld(zoomed, 200, 150);
    expect(after.x).toBeCloseTo(before.x);
    expect(after.y).toBeCloseTo(before.y);
    expect(zoomAt(vp, 1e9, 0, 0).k).toBe(MAX_ZOOM);
    expect(zoomAt(vp, 1e-9, 0, 0).k).toBe(MIN_ZOOM);
    expect(clampZoom(1)).toBe(1);
  });

  it("panBy y centerOn", () => {
    expect(panBy({ x: 1, y: 2, k: 3 }, 4, 5)).toEqual({ x: 5, y: 7, k: 3 });
    const c = centerOn({ x: 0, y: 0, k: 2 }, { x: 10, y: 20 }, 100, 100);
    expect(10 * 2 + c.x).toBe(50);
    expect(20 * 2 + c.y).toBe(50);
  });

  it("boundsOf calcula limites y null si esta vacio", () => {
    expect(boundsOf([{ x: 1, y: 5 }, { x: -3, y: 2 }])).toEqual({ minX: -3, minY: 2, maxX: 1, maxY: 5 });
    expect(boundsOf([])).toBeNull();
  });
});

describe("SpatialGrid", () => {
  it("encuentra el nodo mas cercano dentro del radio y null fuera", () => {
    const grid = new SpatialGrid(new Map([["a", { x: 10, y: 10 }], ["b", { x: 100, y: 100 }], ["c", { x: 104, y: 100 }]]));
    expect(grid.nearest(12, 11, 8)).toBe("a");
    expect(grid.nearest(103, 100, 6)).toBe("c");
    expect(grid.nearest(55, 55, 8)).toBeNull();
  });
});
