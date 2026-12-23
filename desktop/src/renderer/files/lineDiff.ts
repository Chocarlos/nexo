// Diff por lineas entre la version guardada y el borrador del visor de archivos, en el
// mismo modelo que pinta DiffView (un hunk con todo el archivo; DiffView pliega el
// contexto largo). Recorta prefijo y sufijo comunes y solo calcula LCS en el tramo
// central; si ese tramo es enorme, lo muestra como baja + alta en vez de bloquear.
import type { DiffFile, DiffLine } from "../diff/unifiedDiff";

/** Celdas maximas de la tabla LCS (Uint16, ~4 MB). */
const LCS_LIMIT = 2_000_000;

function splitLines(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n").map((line) => (line.endsWith("\r") ? line.slice(0, -1) : line));
  if (text.endsWith("\n")) lines.pop();
  return lines;
}

type Op = "ctx" | "del" | "add";

function lcsOps(a: readonly string[], b: readonly string[]): Op[] {
  const n = a.length;
  const m = b.length;
  const width = m + 1;
  // dp[i][j] = LCS de a[i:] y b[j:]; el recorrido hacia delante deja las bajas antes que las altas.
  const dp = new Uint16Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i * width + j] = a[i] === b[j] ? dp[(i + 1) * width + j + 1] + 1 : Math.max(dp[(i + 1) * width + j], dp[i * width + j + 1]);
    }
  }
  const ops: Op[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { ops.push("ctx"); i++; j++; }
    else if (dp[(i + 1) * width + j] >= dp[i * width + j + 1]) { ops.push("del"); i++; }
    else { ops.push("add"); j++; }
  }
  while (i++ < n) ops.push("del");
  while (j++ < m) ops.push("add");
  return ops;
}

export function buildLineDiff(path: string, before: string, after: string): DiffFile {
  const a = splitLines(before);
  const b = splitLines(after);
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }

  const lines: DiffLine[] = [];
  let oldNo = 1;
  let newNo = 1;
  let ai = 0;
  let bi = 0;
  const push = (op: Op): void => {
    if (op === "ctx") { lines.push({ kind: "ctx", oldNo: oldNo++, newNo: newNo++, text: a[ai++] }); bi++; }
    else if (op === "del") lines.push({ kind: "del", oldNo: oldNo++, newNo: null, text: a[ai++] });
    else lines.push({ kind: "add", oldNo: null, newNo: newNo++, text: b[bi++] });
  };
  for (let k = 0; k < start; k++) push("ctx");
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  const ops: Op[] = midA.length * midB.length <= LCS_LIMIT
    ? lcsOps(midA, midB)
    : [...midA.map((): Op => "del"), ...midB.map((): Op => "add")];
  for (const op of ops) push(op);
  for (let k = endA; k < a.length; k++) push("ctx");

  const additions = lines.filter((line) => line.kind === "add").length;
  const deletions = lines.filter((line) => line.kind === "del").length;
  return {
    path, oldPath: path, newPath: path, status: "M", binary: false,
    hunks: [{
      header: `@@ -1,${a.length} +1,${b.length} @@`, oldStart: 1, oldLines: a.length, newStart: 1, newLines: b.length,
      section: "", lines, additions, deletions, malformed: false,
    }],
    additions, deletions, malformed: false,
  };
}
