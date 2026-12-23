// Lienzo del grafo con pan y zoom. Dos modos con la misma interaccion:
//  - "svg": pastillas con etiqueta (como el board) para grafos pequenos. Un <g> con
//    transform; la escena esta memoizada y el pan/zoom solo toca el atributo transform
//    por ref, sin re-renderizar React por nodo.
//  - "canvas": para mas de ~300 nodos. Se dibuja de forma imperativa (rAF) con culling por
//    viewport y la seleccion se resuelve con una rejilla espacial; no hay React por nodo.
// Los nodos no son enfocables en ninguno de los dos: la alternativa accesible por teclado
// es la lista de nodos (NodeList) y el lienzo admite + - 0 y flechas para mover la vista.
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type MutableRefObject } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "../ui";
import type { NodeRelation } from "./graphLogic";
import { boundsOfNodes, fitViewport, panBy, PILL_HEIGHT, pillWidth, SpatialGrid, SVG_NODE_LIMIT, toWorld, zoomAt, type Point, type Viewport } from "./layout";
import type { GraphEdgeData, GraphNodeData } from "./model";

/** Por encima de este numero de nodos se dibuja en canvas en vez de SVG. */
export { SVG_NODE_LIMIT } from "./layout";
const PAN_THRESHOLD = 4;
const KEY_PAN = 48;

export type CanvasMode = "svg" | "canvas";

export interface GraphCanvasProps {
  readonly nodes: readonly GraphNodeData[];
  readonly edges: readonly GraphEdgeData[];
  readonly positions: ReadonlyMap<string, Point>;
  readonly relation: ReadonlyMap<string, NodeRelation>;
  readonly selectedId: string | null;
  /** Nodos que NO cumplen el filtro activo (se atenuan); null si no hay filtro. */
  readonly dimmed: ReadonlySet<string> | null;
  /** Nodos citados por la ultima respuesta del grafo (se resaltan con un anillo). */
  readonly highlighted: ReadonlySet<string> | null;
  readonly colorOf: (node: GraphNodeData) => string;
  readonly onSelect: (id: string | null) => void;
  /** Cambia cuando hay que reencuadrar (nivel, snapshot). */
  readonly fitKey: string;
  readonly mode?: CanvasMode;
  readonly children?: ReactNode;
}

interface Size { readonly w: number; readonly h: number }

function edgeClass(edge: GraphEdgeData, selectedId: string | null): string {
  const parts = ["gedge"];
  if (edge.kind === "tested_by") parts.push("tst");
  if (selectedId !== null) {
    if (edge.src === selectedId) parts.push("hot");
    else if (edge.dst === selectedId) parts.push("in");
  }
  return parts.join(" ");
}

interface SceneProps extends Omit<GraphCanvasProps, "onSelect" | "fitKey" | "mode" | "children"> {
  readonly groupRef: MutableRefObject<SVGGElement | null>;
}

const SvgScene = memo(function SvgScene({ nodes, edges, positions, relation, selectedId, dimmed, highlighted, colorOf, groupRef }: SceneProps) {
  return (
    <g ref={groupRef}>
      {edges.map((edge) => {
        const a = positions.get(edge.src);
        const b = positions.get(edge.dst);
        if (!a || !b) return null;
        return <line key={`${edge.src}>${edge.dst}:${edge.kind}`} className={edgeClass(edge, selectedId)} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
      })}
      {nodes.map((node) => {
        const p = positions.get(node.id);
        if (!p) return null;
        const rel = relation.get(node.id) ?? (selectedId ? "dim" : "idle");
        const width = pillWidth(node.name);
        const cls = ["gnode", node.kind === "test" ? "test" : "", rel, dimmed?.has(node.id) ? "dim" : "", highlighted?.has(node.id) ? "asked" : ""].filter(Boolean).join(" ");
        return (
          <g key={node.id} className={cls} data-id={node.id} transform={`translate(${p.x} ${p.y})`}>
            <rect className="gpill" x={-width / 2} y={-PILL_HEIGHT / 2} width={width} height={PILL_HEIGHT} rx={13} />
            <circle cx={-width / 2 + 13} cy={0} r={4} fill={colorOf(node)} />
            <text x={-width / 2 + 23} y={0} dominantBaseline="central">{node.name.length > 30 ? `${node.name.slice(0, 29)}…` : node.name}</text>
          </g>
        );
      })}
    </g>
  );
});

function resolveColor(host: Element, value: string): string {
  const match = /^var\((--[a-z0-9-]+)\)$/i.exec(value.trim());
  if (!match) return value;
  return getComputedStyle(host).getPropertyValue(match[1]).trim() || "#888";
}

export function GraphCanvas(props: GraphCanvasProps) {
  const { nodes, edges, positions, relation, selectedId, dimmed, highlighted, colorOf, onSelect, fitKey, children } = props;
  const { t } = useTranslation("graph");
  const mode: CanvasMode = props.mode ?? (nodes.length > SVG_NODE_LIMIT ? "canvas" : "svg");
  const hostRef = useRef<HTMLDivElement>(null);
  const groupRef = useRef<SVGGElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState<Size>({ w: 0, h: 0 });
  const [vp, setVp] = useState<Viewport>({ x: 0, y: 0, k: 1 });
  const vpRef = useRef(vp);
  vpRef.current = vp;
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const fittedFor = useRef<string | null>(null);
  const drag = useRef<{ id: number; x: number; y: number; vp: Viewport; moved: boolean } | null>(null);
  const suppressClick = useRef(false);

  // Tamano del lienzo.
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const read = () => setSize((previous) => {
      const w = host.clientWidth || 800;
      const h = host.clientHeight || 520;
      return previous.w === w && previous.h === h ? previous : { w, h };
    });
    read();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(read);
    observer.observe(host);
    return () => observer.disconnect();
  }, []);

  const bounds = useMemo(() => boundsOfNodes(nodes, positions, mode === "svg"), [nodes, positions, mode]);
  const fit = useCallback(() => setVp(fitViewport(bounds, sizeRef.current.w, sizeRef.current.h, mode === "svg" ? 70 : 40)), [bounds, mode]);

  // Reencuadra al cambiar de nivel/snapshot (no en cada filtro) y al conocer el tamano.
  useLayoutEffect(() => {
    if (size.w === 0) return;
    const key = `${fitKey}|${mode}`;
    if (fittedFor.current === key) return;
    fittedFor.current = key;
    fit();
  }, [fitKey, mode, size.w, fit]);

  // Pan/zoom en modo SVG: solo el atributo transform.
  useLayoutEffect(() => {
    groupRef.current?.setAttribute("transform", `translate(${vp.x} ${vp.y}) scale(${vp.k})`);
  }, [vp, mode, nodes, edges]);

  // Rueda: zoom en el cursor (listener nativo no pasivo para poder evitar el scroll de la pagina).
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = host.getBoundingClientRect();
      setVp((current) => zoomAt(current, Math.exp(-event.deltaY * 0.0016), event.clientX - rect.left, event.clientY - rect.top));
    };
    host.addEventListener("wheel", onWheel, { passive: false });
    return () => host.removeEventListener("wheel", onWheel);
  }, []);

  // ───── Canvas ─────
  const grid = useMemo(() => (mode === "canvas" ? new SpatialGrid(positions, 48) : null), [mode, positions]);
  const frame = useRef(0);
  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    const host = hostRef.current;
    if (!canvas || !host) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try { ctx = canvas.getContext("2d"); } catch { ctx = null; }
    if (!ctx) return;
    const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
    const { w, h } = sizeRef.current;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const view = vpRef.current;
    const css = (name: string, fallback: string) => getComputedStyle(host).getPropertyValue(name).trim() || fallback;
    const cLine = css("--line2", "#8884");
    const cAcc = css("--acc", "#4a8cff");
    const cWarn = css("--warn", "#e8a33d");
    const cTx = css("--tx", "#eee");
    const cTx3 = css("--tx3", "#999");
    // Un getComputedStyle por COLOR distinto y fotograma, no por nodo (20 000 nodos = 20 000 llamadas).
    const colorCache = new Map<string, string>();
    const fillOf = (node: GraphNodeData) => {
      const value = colorOf(node);
      let resolved = colorCache.get(value);
      if (resolved === undefined) {
        resolved = resolveColor(host, value);
        colorCache.set(value, resolved);
      }
      return resolved;
    };
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(dpr * view.k, 0, 0, dpr * view.k, dpr * view.x, dpr * view.y);
    const margin = 24 / view.k;
    const minX = -view.x / view.k - margin;
    const minY = -view.y / view.k - margin;
    const maxX = (w - view.x) / view.k + margin;
    const maxY = (h - view.y) / view.k + margin;
    const visible = (p: Point) => p.x >= minX && p.x <= maxX && p.y >= minY && p.y <= maxY;
    const px = 1 / view.k;

    // Aristas: base, luego las de la seleccion encima.
    ctx.lineWidth = px;
    ctx.strokeStyle = cLine;
    ctx.globalAlpha = 0.55;
    ctx.beginPath();
    const hot: GraphEdgeData[] = [];
    for (const edge of edges) {
      const a = positions.get(edge.src);
      const b = positions.get(edge.dst);
      if (!a || !b || (!visible(a) && !visible(b))) continue;
      if (selectedId !== null && (edge.src === selectedId || edge.dst === selectedId)) { hot.push(edge); continue; }
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
    for (const edge of hot) {
      const a = positions.get(edge.src) as Point;
      const b = positions.get(edge.dst) as Point;
      ctx.lineWidth = 1.8 * px;
      ctx.strokeStyle = edge.src === selectedId ? cAcc : cWarn;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }

    // Nodos: radio constante en pantalla.
    const r = 4.5 * px;
    const labels: { node: GraphNodeData; p: Point }[] = [];
    for (const node of nodes) {
      const p = positions.get(node.id);
      if (!p || !visible(p)) continue;
      const rel = relation.get(node.id);
      const dim = dimmed?.has(node.id) || (selectedId !== null && !rel);
      ctx.globalAlpha = dim ? 0.22 : 1;
      ctx.fillStyle = fillOf(node);
      ctx.beginPath();
      ctx.arc(p.x, p.y, rel === "sel" ? r * 1.8 : r, 0, Math.PI * 2);
      ctx.fill();
      if (node.kind === "test") {
        ctx.strokeStyle = cTx3;
        ctx.lineWidth = px;
        ctx.stroke();
      }
      if (rel === "sel" || highlighted?.has(node.id)) {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = cAcc;
        ctx.lineWidth = 2 * px;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r * 2.6, 0, Math.PI * 2);
        ctx.stroke();
      } else if (rel === "dnt" || rel === "chain") {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = cWarn;
        ctx.lineWidth = 1.5 * px;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r * 1.7, 0, Math.PI * 2);
        ctx.stroke();
      } else if (rel === "dep") {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = cAcc;
        ctx.lineWidth = 1.5 * px;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r * 1.7, 0, Math.PI * 2);
        ctx.stroke();
      }
      if (rel === "sel" || rel === "dep" || rel === "dnt" || highlighted?.has(node.id) || (view.k >= 1.4 && labels.length < 300)) labels.push({ node, p });
    }
    ctx.globalAlpha = 1;
    ctx.font = `${11.5 * px}px ui-monospace, "Geist Mono", Consolas, monospace`;
    ctx.fillStyle = cTx;
    ctx.textBaseline = "middle";
    for (const { node, p } of labels.slice(0, 400)) ctx.fillText(node.name, p.x + 9 * px, p.y);
  }, [nodes, edges, positions, relation, selectedId, dimmed, highlighted, colorOf]);

  useEffect(() => {
    if (mode !== "canvas") return;
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame.current);
  }, [mode, draw, vp, size]);

  // ───── Interaccion ─────
  const selectAt = (clientX: number, clientY: number, target: EventTarget | null) => {
    if (mode === "svg") {
      const element = (target as Element | null)?.closest?.("[data-id]");
      const id = element?.getAttribute("data-id") ?? null;
      onSelect(id);
      return;
    }
    const host = hostRef.current;
    if (!host || !grid) return;
    const rect = host.getBoundingClientRect();
    const world = toWorld(vpRef.current, clientX - rect.left, clientY - rect.top);
    onSelect(grid.nearest(world.x, world.y, 10 / vpRef.current.k));
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, vp: vpRef.current, moved: false };
    try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* sin captura: el pan sigue funcionando dentro del lienzo */ }
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.id !== event.pointerId) return;
    const dx = event.clientX - state.x;
    const dy = event.clientY - state.y;
    if (!state.moved && Math.hypot(dx, dy) < PAN_THRESHOLD) return;
    state.moved = true;
    setVp({ k: state.vp.k, x: state.vp.x + dx, y: state.vp.y + dy });
  };
  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.id !== event.pointerId) return;
    drag.current = null;
    suppressClick.current = state.moved;
    try { event.currentTarget.releasePointerCapture?.(event.pointerId); } catch { /* idem */ }
  };
  const onClick = (event: React.MouseEvent<HTMLDivElement>) => {
    if ((event.target as Element).closest?.(".gcontrols, .gcanvas-overlay")) return;
    if (suppressClick.current) {
      suppressClick.current = false;
      return;
    }
    selectAt(event.clientX, event.clientY, event.target);
  };

  const zoomBy = (factor: number) => setVp((current) => zoomAt(current, factor, sizeRef.current.w / 2, sizeRef.current.h / 2));
  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    const step = KEY_PAN;
    switch (event.key) {
      case "+": case "=": zoomBy(1.25); break;
      case "-": case "_": zoomBy(0.8); break;
      case "0": fit(); break;
      case "ArrowLeft": setVp((current) => panBy(current, step, 0)); break;
      case "ArrowRight": setVp((current) => panBy(current, -step, 0)); break;
      case "ArrowUp": setVp((current) => panBy(current, 0, step)); break;
      case "ArrowDown": setVp((current) => panBy(current, 0, -step)); break;
      default: return;
    }
    event.preventDefault();
  };

  return (
    <div
      ref={hostRef}
      className={`gcanvas gcanvas-${mode}`}
      role="group"
      aria-label={t("canvas.label")}
      aria-describedby="graph-canvas-hint"
      aria-keyshortcuts="+ - 0 ArrowLeft ArrowRight ArrowUp ArrowDown"
      tabIndex={0}
      data-mode={mode}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onClick={onClick}
      onKeyDown={onKeyDown}
    >
      <span id="graph-canvas-hint" className="sr">{t("canvas.hint")}</span>
      {mode === "svg" ? (
        <svg className="gsvg" width="100%" height="100%" aria-hidden="true">
          <SvgScene nodes={nodes} edges={edges} positions={positions} relation={relation} selectedId={selectedId} dimmed={dimmed} highlighted={highlighted} colorOf={colorOf} groupRef={groupRef} />
        </svg>
      ) : (
        <canvas ref={canvasRef} className="gcanvas-surface" style={{ width: size.w || "100%", height: size.h || "100%" }} aria-hidden="true" />
      )}
      {nodes.length === 0 ? <p className="gcanvas-empty meta">{t("canvas.noNodes")}</p> : null}
      {mode === "canvas" ? <span className="gcanvas-mode pill mut">{t("canvas.simplified", { count: nodes.length })}</span> : null}
      <div className="gcanvas-overlay">{children}</div>
      <div className="gcontrols zoom">
        <button type="button" className="ib" aria-label={t("canvas.zoomIn")} onClick={() => zoomBy(1.25)}><Icon name="plus" /></button>
        <button type="button" className="ib" aria-label={t("canvas.zoomOut")} onClick={() => zoomBy(0.8)}>
          <svg className="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14" /></svg>
        </button>
        <button type="button" className="ib" aria-label={t("canvas.fit")} onClick={fit}><Icon name="fit" /></button>
      </div>
    </div>
  );
}
