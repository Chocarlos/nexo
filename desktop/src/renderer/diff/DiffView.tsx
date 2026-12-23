// Visor de diff de UN archivo (direccion visual v1: Conversacion.dc.html, pestana Cambios).
// Cabecera sticky con ruta y acciones opcionales, cabecera de hunk con acciones opcionales,
// rejilla `40px 40px 16px 1fr` y virtualizacion con altura fija de linea (20 px) cuando el
// archivo es largo. Los botones solo se pintan si llega su callback: el visor no inventa
// capacidades que el runtime no expone.
import "./diff.css";
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useMemo, useState, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import type { DiffFile, DiffHunk, DiffLine } from "./unifiedDiff";

export const LINE_HEIGHT = 20;
export const HUNK_HEIGHT = 28;
export const FOLD_HEIGHT = 26;
/** A partir de este numero de filas se virtualiza. */
export const VIRTUALIZE_THRESHOLD = 400;
/** Lineas de contexto que se conservan junto a cada cambio al plegar. */
const CONTEXT_EDGE = 3;
/** Minimo de lineas plegadas para que merezca la pena ocultarlas. */
const MIN_FOLD = 3;

export type DiffRow =
  | { type: "hunk"; hunkIndex: number; hunk: DiffHunk }
  | { type: "line"; line: DiffLine }
  | { type: "fold"; key: string; count: number };

export interface DiffViewProps {
  file: DiffFile;
  onRevertHunk?: (file: DiffFile, hunk: DiffHunk, hunkIndex: number) => void;
  onStageHunk?: (file: DiffFile, hunk: DiffHunk, hunkIndex: number) => void;
  onOpenFile?: (file: DiffFile) => void;
  onStageFile?: (file: DiffFile) => void;
  onRevertFile?: (file: DiffFile) => void;
  /** Filas a partir de las cuales se virtualiza (por defecto 400). */
  virtualizeThreshold?: number;
  /** Altura maxima del cuerpo cuando el visor no esta en un contenedor acotado. */
  maxHeight?: number | string;
  className?: string;
}

function hunkRows(hunk: DiffHunk, hunkIndex: number, expanded: ReadonlySet<string>): DiffRow[] {
  const rows: DiffRow[] = [{ type: "hunk", hunkIndex, hunk }];
  const lines = hunk.lines;
  let i = 0;
  while (i < lines.length) {
    if (lines[i].kind !== "ctx") {
      rows.push({ type: "line", line: lines[i] });
      i++;
      continue;
    }
    let end = i;
    while (end < lines.length && lines[end].kind === "ctx") end++;
    const run = end - i;
    const leading = i === 0 && end < lines.length;
    const trailing = end === lines.length && i > 0;
    const keepBefore = leading ? 0 : CONTEXT_EDGE; // lineas pegadas al cambio anterior
    const keepAfter = trailing ? 0 : CONTEXT_EDGE; // lineas pegadas al cambio siguiente
    const hidden = run - keepBefore - keepAfter;
    const key = `${hunkIndex}:${i}`;
    if (hidden >= MIN_FOLD && !expanded.has(key)) {
      for (let k = i; k < i + keepBefore; k++) rows.push({ type: "line", line: lines[k] });
      rows.push({ type: "fold", key, count: hidden });
      for (let k = end - keepAfter; k < end; k++) rows.push({ type: "line", line: lines[k] });
    } else {
      for (let k = i; k < end; k++) rows.push({ type: "line", line: lines[k] });
    }
    i = end;
  }
  return rows;
}

/** Aplana el archivo en filas (cabeceras de hunk, lineas y pliegues de contexto largo). */
export function buildDiffRows(file: DiffFile, expanded: ReadonlySet<string> = new Set()): DiffRow[] {
  const rows: DiffRow[] = [];
  file.hunks.forEach((hunk, index) => {
    for (const row of hunkRows(hunk, index, expanded)) rows.push(row);
  });
  return rows;
}

function rowHeight(row: DiffRow): number {
  return row.type === "line" ? LINE_HEIGHT : row.type === "hunk" ? HUNK_HEIGHT : FOLD_HEIGHT;
}

function maxCodeLength(rows: readonly DiffRow[]): number {
  let max = 0;
  for (const row of rows) {
    if (row.type === "line" && row.line.text.length > max) max = row.line.text.length;
  }
  return max;
}

function signOf(line: DiffLine): string {
  return line.kind === "add" ? "+" : line.kind === "del" ? "-" : "";
}

interface RowActions {
  file: DiffFile;
  onRevertHunk?: DiffViewProps["onRevertHunk"];
  onStageHunk?: DiffViewProps["onStageHunk"];
  onExpand: (key: string) => void;
}

interface DiffRowViewProps {
  row: DiffRow;
  actions: RowActions;
  /** aria-rowindex (1-based) cuando el visor esta virtualizado. */
  rowIndex?: number;
  style?: CSSProperties;
}

const DiffRowView = memo(function DiffRowView({ row, actions, rowIndex, style }: DiffRowViewProps) {
  const { t } = useTranslation("diff");
  if (row.type === "line") {
    const { line } = row;
    return (
      <div className={`dl ${line.kind}`} role="row" aria-rowindex={rowIndex} style={style}>
        <span role="cell">{line.oldNo ?? ""}</span>
        <span role="cell">{line.newNo ?? ""}</span>
        <span role="cell">{signOf(line)}</span>
        <span role="cell">
          {line.text}
          {line.noNewline ? <span className="dv-nonl">{"  \\ " + t("view.noNewline")}</span> : null}
        </span>
      </div>
    );
  }
  if (row.type === "fold") {
    return (
      <div className="hunk dv-fold" role="row" aria-rowindex={rowIndex} style={style}>
        <div className="dv-hunk-in" role="none">
          <span className="dv-hunk-t" role="cell">
            {t("view.hiddenLines", { count: row.count })}
          </span>
          <span role="cell">
            <button type="button" className="btn sm ghost" onClick={() => actions.onExpand(row.key)}>
              {t("view.expand")}
            </button>
          </span>
        </div>
      </div>
    );
  }
  const { hunk, hunkIndex } = row;
  const { file, onStageHunk, onRevertHunk } = actions;
  return (
    <div className="hunk" role="row" aria-rowindex={rowIndex} style={style}>
      <div className="dv-hunk-in" role="none">
        <span className="dv-hunk-t" role="cell" title={hunk.header}>
          {hunk.header}
        </span>
        {onStageHunk || onRevertHunk ? (
          <span className="dv-hunk-acts" role="cell">
            {onStageHunk ? (
              <button
                type="button"
                className="btn sm ghost"
                aria-label={t("view.stageHunkLabel", { header: hunk.header })}
                onClick={() => onStageHunk(file, hunk, hunkIndex)}
              >
                {t("view.stageHunk")}
              </button>
            ) : null}
            {onRevertHunk ? (
              <button
                type="button"
                className="btn sm ghost danger"
                aria-label={t("view.revertHunkLabel", { header: hunk.header })}
                onClick={() => onRevertHunk(file, hunk, hunkIndex)}
              >
                {t("view.revertHunk")}
              </button>
            ) : null}
          </span>
        ) : null}
      </div>
    </div>
  );
});

interface BodyProps {
  rows: readonly DiffRow[];
  actions: RowActions;
  label: string;
  maxHeight?: number | string;
  codeLength: number;
}

function PlainBody({ rows, actions, label, maxHeight }: BodyProps) {
  return (
    <div className="dv-body" role="table" aria-label={label} tabIndex={0} style={maxHeight === undefined ? undefined : { maxHeight }}>
      <div className="dv-rows" role="rowgroup">
        {rows.map((row, index) => (
          <DiffRowView key={rowKey(row, index)} row={row} actions={actions} />
        ))}
      </div>
    </div>
  );
}

function rowKey(row: DiffRow, index: number): string {
  if (row.type === "hunk") return `h${row.hunkIndex}`;
  if (row.type === "fold") return `f${row.key}`;
  return `l${index}`;
}

function VirtualBody({ rows, actions, label, maxHeight, codeLength }: BodyProps) {
  // El contenedor con scroll vive en este mismo componente: el ref ya esta enlazado
  // cuando el virtualizador arranca su efecto de layout.
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollEl,
    estimateSize: (index) => rowHeight(rows[index]),
    overscan: 12,
  });
  const items = virtualizer.getVirtualItems();
  const innerStyle: CSSProperties = {
    height: virtualizer.getTotalSize(),
    minWidth: "100%",
    width: `calc(${96 + 24}px + ${codeLength}ch)`,
  };
  return (
    <div
      ref={setScrollEl}
      className="dv-body dv-virtual"
      role="table"
      aria-label={label}
      aria-rowcount={rows.length}
      tabIndex={0}
      style={maxHeight === undefined ? undefined : { maxHeight }}
    >
      <div className="dv-rows dv-rows-virtual" role="rowgroup" style={innerStyle}>
        {items.map((item) => (
          <DiffRowView
            key={item.key}
            row={rows[item.index]}
            actions={actions}
            rowIndex={item.index + 1}
            style={{ position: "absolute", top: 0, left: 0, right: 0, height: rowHeight(rows[item.index]), transform: `translateY(${item.start}px)` }}
          />
        ))}
      </div>
    </div>
  );
}

export function DiffView({
  file,
  onRevertHunk,
  onStageHunk,
  onOpenFile,
  onStageFile,
  onRevertFile,
  virtualizeThreshold = VIRTUALIZE_THRESHOLD,
  maxHeight,
  className,
}: DiffViewProps) {
  const { t } = useTranslation("diff");
  // El estado de pliegues expandidos pertenece a un archivo concreto.
  const [expandedState, setExpandedState] = useState<{ file: DiffFile; keys: ReadonlySet<string> }>(() => ({ file, keys: new Set() }));
  const expanded = expandedState.file === file ? expandedState.keys : EMPTY_SET;
  const rows = useMemo(() => buildDiffRows(file, expanded), [file, expanded]);
  const codeLength = useMemo(() => maxCodeLength(rows), [rows]);
  const virtualized = rows.length > virtualizeThreshold;

  const actions = useMemo<RowActions>(
    () => ({
      file,
      onRevertHunk,
      onStageHunk,
      onExpand: (key: string) =>
        setExpandedState((prev) => {
          const base = prev.file === file ? prev.keys : EMPTY_SET;
          return { file, keys: new Set(base).add(key) };
        }),
    }),
    [file, onRevertHunk, onStageHunk],
  );

  const label = t("view.label", { path: file.path });
  const hasRows = rows.length > 0;
  const statusLabel = t(`status.${file.status}`);

  return (
    <div className={`dv${className ? ` ${className}` : ""}`}>
      <div className="dv-head">
        <span className="mono ttl dv-path" title={file.path}>
          <bdi>{file.path || "—"}</bdi>
        </span>
        <span className="dv-counts">
          <span className="add">+{file.additions}</span>
          <span className="del">{"−"}{file.deletions}</span>
        </span>
        <span className="meta mono dv-status">
          <span aria-hidden="true">{file.status}</span>
          <span className="sr">{statusLabel}</span>
        </span>
        {onOpenFile ? (
          <button type="button" className="btn sm ghost" onClick={() => onOpenFile(file)}>
            {t("view.openFile")}
          </button>
        ) : null}
        {onStageFile ? (
          <button type="button" className="btn sm" onClick={() => onStageFile(file)}>
            {t("view.stageFile")}
          </button>
        ) : null}
        {onRevertFile ? (
          <button type="button" className="btn sm ghost danger" onClick={() => onRevertFile(file)}>
            {t("view.revertFile")}
          </button>
        ) : null}
      </div>
      {file.status === "R" && file.oldPath ? <p className="meta dv-note">{t("view.renamedFrom", { path: file.oldPath })}</p> : null}
      {file.malformed ? (
        <p className="meta dv-note dv-warn" role="note">
          {t("view.malformed")}
        </p>
      ) : null}
      {file.binary ? <p className="meta dv-note">{t("view.binary")}</p> : null}
      {!file.binary && !hasRows && !file.malformed ? <p className="meta dv-note">{t("view.noContent")}</p> : null}
      {hasRows ? (
        virtualized ? (
          <VirtualBody rows={rows} actions={actions} label={label} maxHeight={maxHeight ?? "70vh"} codeLength={codeLength} />
        ) : (
          <PlainBody rows={rows} actions={actions} label={label} maxHeight={maxHeight} codeLength={codeLength} />
        )
      ) : null}
    </div>
  );
}

const EMPTY_SET: ReadonlySet<string> = new Set();
