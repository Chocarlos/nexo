// Layout y geometria del lienzo del grafo. Determinista y casi lineal: las comunidades
// se empaquetan como circulos en espiral. SVG usa filas de pastillas sin colisiones;
// canvas usa espiral de girasol (phyllotaxis). Si todos traen posicion (x, y en 0..100) se
// respeta. Sin dependencias ni DOM.
import type { GraphNodeData } from "./model";

export interface Point { readonly x: number; readonly y: number }
export interface Viewport { readonly x: number; readonly y: number; readonly k: number }
export interface Bounds { readonly minX: number; readonly minY: number; readonly maxX: number; readonly maxY: number }

export const MIN_ZOOM = 0.05;
export const MAX_ZOOM = 6;
/** El layout de etiquetas y la seleccion de renderer comparten el mismo limite. */
export const SVG_NODE_LIMIT = 300;
export const PILL_HEIGHT = 26;
const PILL_GAP = 14;
/** Mundo (unidades) al que se escalan las posiciones 0..100 de la demo. */
const POSITIONED_WIDTH = 1000;
const POSITIONED_HEIGHT = 580;
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

export interface LayoutOptions {
  /** Separacion entre nodos de una comunidad (unidades de mundo). */
  readonly spacing?: number;
}

/** Filas compactas dentro de una comunidad, con espacio para toda la pastilla. */
function layoutPills(members: readonly GraphNodeData[], spacing: number): { points: Map<string, Point>; radius: number } {
  const gap = Math.max(PILL_GAP, spacing / 2);
  const widths = members.map((node) => pillWidth(node.name));
  const targetWidth = Math.max(...widths, Math.sqrt(widths.reduce((sum, width) => sum + width + gap, 0) * (PILL_HEIGHT + gap) * 1.8));
  const points = new Map<string, Point>();
  let x = 0;
  let y = 0;
  for (let i = 0; i < members.length; i++) {
    const width = widths[i];
    if (x > 0 && x + width > targetWidth) {
      x = 0;
      y += PILL_HEIGHT + gap;
    }
    points.set(members[i].id, { x: x + width / 2, y });
    x += width + gap;
  }
  const bounds = boundsOfNodes(members, points, true) as Bounds;
  const cx = (bounds.minX + bounds.maxX) / 2;
  const cy = (bounds.minY + bounds.maxY) / 2;
  for (const [id, point] of points) points.set(id, { x: point.x - cx, y: point.y - cy });
  return { points, radius: Math.hypot(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY) / 2 };
}

export function computeLayout(nodes: readonly GraphNodeData[], options: LayoutOptions = {}): Map<string, Point> {
  const positions = new Map<string, Point>();
  if (nodes.length === 0) return positions;
  if (nodes.every((node) => typeof node.x === "number" && typeof node.y === "number")) {
    for (const node of nodes) positions.set(node.id, { x: (node.x as number) * (POSITIONED_WIDTH / 100), y: (node.y as number) * (POSITIONED_HEIGHT / 100) });
    return positions;
  }
  const spacing = options.spacing ?? 28;
  const labelled = nodes.length <= SVG_NODE_LIMIT;

  const groups = new Map<string, GraphNodeData[]>();
  for (const node of nodes) {
    const key = node.community ?? (node.kind === "test" ? "~tests" : "~none");
    let group = groups.get(key);
    if (!group) groups.set(key, (group = []));
    group.push(node);
  }
  const ordered = [...groups.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));

  const placed: { cx: number; cy: number; r: number }[] = [];
  const gap = spacing * 2;
  for (const [, members] of ordered) {
    members.sort((a, b) => a.path.localeCompare(b.path) || a.id.localeCompare(b.id));
    const pills = labelled ? layoutPills(members, spacing) : null;
    const radius = pills?.radius ?? (spacing * Math.sqrt(members.length) * 0.62 + spacing);
    let cx = 0;
    let cy = 0;
    if (placed.length > 0) {
      // Fallback fuera del extremo derecho: si la busqueda acotada se agota,
      // nunca devolver el origen ocupado por otra comunidad.
      cx = Math.max(...placed.map((other) => other.cx + other.r)) + radius + gap;
      // Primer hueco de una espiral alrededor del origen que no solape con lo ya colocado.
      for (let step = 1; step < 20_000; step++) {
        const angle = step * 0.45;
        const dist = spacing * 0.9 * Math.sqrt(step) * 1.4;
        const x = Math.cos(angle) * dist;
        const y = Math.sin(angle) * dist;
        if (placed.every((other) => Math.hypot(other.cx - x, other.cy - y) >= other.r + radius + gap)) {
          cx = x;
          cy = y;
          break;
        }
      }
    }
    placed.push({ cx, cy, r: radius });
    members.forEach((node, index) => {
      const pill = pills?.points.get(node.id);
      if (pill) {
        positions.set(node.id, { x: cx + pill.x, y: cy + pill.y });
        return;
      }
      const angle = index * GOLDEN_ANGLE;
      const dist = spacing * 0.62 * Math.sqrt(index + 0.5);
      positions.set(node.id, { x: cx + Math.cos(angle) * dist, y: cy + Math.sin(angle) * dist });
    });
  }
  return positions;
}

export function boundsOf(points: Iterable<Point>): Bounds | null {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let any = false;
  for (const point of points) {
    any = true;
    if (point.x < minX) minX = point.x;
    if (point.y < minY) minY = point.y;
    if (point.x > maxX) maxX = point.x;
    if (point.y > maxY) maxY = point.y;
  }
  return any ? { minX, minY, maxX, maxY } : null;
}

/** Limites de la escena, incluyendo el rectangulo completo de las etiquetas SVG. */
export function boundsOfNodes(nodes: readonly GraphNodeData[], positions: ReadonlyMap<string, Point>, labelled: boolean): Bounds | null {
  return boundsOf((function* () {
    for (const node of nodes) {
      const point = positions.get(node.id);
      if (!point) continue;
      const halfWidth = labelled ? pillWidth(node.name) / 2 : 0;
      const halfHeight = labelled ? PILL_HEIGHT / 2 : 0;
      yield { x: point.x - halfWidth, y: point.y - halfHeight };
      yield { x: point.x + halfWidth, y: point.y + halfHeight };
    }
  })());
}

export function clampZoom(k: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, k));
}

/** Viewport que encuadra `bounds` dentro de un lienzo de width x height. */
export function fitViewport(bounds: Bounds | null, width: number, height: number, padding = 48, maxK = 1.6): Viewport {
  if (!bounds || width <= 0 || height <= 0) return { x: 0, y: 0, k: 1 };
  const w = Math.max(1, bounds.maxX - bounds.minX);
  const h = Math.max(1, bounds.maxY - bounds.minY);
  const k = clampZoom(Math.min(maxK, (width - padding * 2) / w, (height - padding * 2) / h));
  return { k, x: width / 2 - ((bounds.minX + bounds.maxX) / 2) * k, y: height / 2 - ((bounds.minY + bounds.maxY) / 2) * k };
}

/** Zoom multiplicativo manteniendo fijo el punto (cx, cy) de la pantalla. */
export function zoomAt(vp: Viewport, factor: number, cx: number, cy: number): Viewport {
  const k = clampZoom(vp.k * factor);
  const ratio = k / vp.k;
  return { k, x: cx - (cx - vp.x) * ratio, y: cy - (cy - vp.y) * ratio };
}

export function panBy(vp: Viewport, dx: number, dy: number): Viewport {
  return { ...vp, x: vp.x + dx, y: vp.y + dy };
}

export function toWorld(vp: Viewport, sx: number, sy: number): Point {
  return { x: (sx - vp.x) / vp.k, y: (sy - vp.y) / vp.k };
}

/** Centra el viewport en un punto del mundo sin cambiar el zoom. */
export function centerOn(vp: Viewport, point: Point, width: number, height: number): Viewport {
  return { k: vp.k, x: width / 2 - point.x * vp.k, y: height / 2 - point.y * vp.k };
}

/** Rejilla espacial para hit-testing O(1) medio en el modo canvas. */
export class SpatialGrid {
  private readonly cells = new Map<string, string[]>();
  private readonly points: ReadonlyMap<string, Point>;
  private readonly cell: number;
  constructor(points: ReadonlyMap<string, Point>, cell = 40) {
    this.points = points;
    this.cell = cell;
    for (const [id, point] of points) {
      const key = `${Math.floor(point.x / cell)},${Math.floor(point.y / cell)}`;
      let bucket = this.cells.get(key);
      if (!bucket) this.cells.set(key, (bucket = []));
      bucket.push(id);
    }
  }
  /** Nodo mas cercano a (x, y) dentro de `radius` unidades de mundo. */
  nearest(x: number, y: number, radius: number): string | null {
    const span = Math.ceil(radius / this.cell);
    const cx = Math.floor(x / this.cell);
    const cy = Math.floor(y / this.cell);
    let best: string | null = null;
    let bestDist = radius;
    for (let ix = cx - span; ix <= cx + span; ix++) {
      for (let iy = cy - span; iy <= cy + span; iy++) {
        const bucket = this.cells.get(`${ix},${iy}`);
        if (!bucket) continue;
        for (const id of bucket) {
          const point = this.points.get(id) as Point;
          const dist = Math.hypot(point.x - x, point.y - y);
          if (dist <= bestDist) {
            best = id;
            bestDist = dist;
          }
        }
      }
    }
    return best;
  }
}

/** Anchura estimada (px de mundo) de la etiqueta de una pastilla en el modo SVG. */
export function pillWidth(label: string): number {
  // Geist Mono 11.5 px: reserva 7 px por caracter visible (incluida la elipsis)
  // y 30 px para icono/margenes. El texto de SVG muestra como maximo 30 caracteres.
  return 30 + Math.min(30, label.length) * 7;
}
