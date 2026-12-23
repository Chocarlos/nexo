// Parser puro de diff unificado (git y no-git). Nunca lanza: ante entrada corrupta
// devuelve lo que pudo leer y marca `malformed`. Complejidad lineal en el numero de
// lineas (una pasada, sin regex con retroceso sobre el cuerpo de los hunks).
//
// Convenciones:
// - Los finales de linea \r\n se normalizan a \n (se descarta el \r final de cada linea).
// - Las lineas fuera de un hunk que no son cabeceras reconocibles (prefacio de commit,
//   texto markdown alrededor) se ignoran sin marcar error.
// - El cuerpo de un hunk se delimita con los contadores de su cabecera `@@ -a,b +c,d @@`;
//   si el diff trae contadores incorrectos (habitual en parches escritos por un modelo)
//   se acepta el cuerpo igualmente y se marca `malformed`.

export type DiffFileStatus = "A" | "M" | "D" | "R";
export type DiffLineKind = "add" | "del" | "ctx";

export interface DiffLine {
  kind: DiffLineKind;
  /** Numero de linea en el archivo viejo (null en altas). */
  oldNo: number | null;
  /** Numero de linea en el archivo nuevo (null en bajas). */
  newNo: number | null;
  /** Contenido sin el signo inicial. */
  text: string;
  /** Siguio `\ No newline at end of file` a esta linea. */
  noNewline?: boolean;
}

export interface DiffHunk {
  /** Cabecera tal cual (`@@ -a,b +c,d @@ contexto`). */
  header: string;
  oldStart: number;
  oldLines: number;
  newStart: number;
  newLines: number;
  /** Texto de contexto tras el segundo `@@` (nombre de funcion, etc.). */
  section: string;
  lines: DiffLine[];
  additions: number;
  deletions: number;
  /** Los contadores de la cabecera no cuadran con el cuerpo, o el hunk esta truncado. */
  malformed: boolean;
}

export interface DiffFile {
  /** Ruta mostrada: la nueva, o la vieja en bajas. */
  path: string;
  oldPath: string | null;
  newPath: string | null;
  status: DiffFileStatus;
  binary: boolean;
  hunks: DiffHunk[];
  additions: number;
  deletions: number;
  malformed: boolean;
}

export interface ParsedDiff {
  files: DiffFile[];
  additions: number;
  deletions: number;
  malformed: boolean;
}

const HUNK_RE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/;
const DEV_NULL = "/dev/null";

interface FileDraft {
  file: DiffFile;
  git: boolean;
  sawOld: boolean;
  sawNew: boolean;
  renameFrom: string | null;
  renameTo: string | null;
  isNew: boolean;
  isDeleted: boolean;
  gitOld: string | null;
  gitNew: string | null;
}

function newDraft(git: boolean): FileDraft {
  return {
    file: { path: "", oldPath: null, newPath: null, status: "M", binary: false, hunks: [], additions: 0, deletions: 0, malformed: false },
    git,
    sawOld: false,
    sawNew: false,
    renameFrom: null,
    renameTo: null,
    isNew: false,
    isDeleted: false,
    gitOld: null,
    gitNew: null,
  };
}

/** Quita comillas estilo git (`"a/\303\241.txt"`) y decodifica escapes C y octales. */
function unquote(raw: string): string {
  if (raw.length < 2 || raw.charCodeAt(0) !== 34 || raw.charCodeAt(raw.length - 1) !== 34) return raw;
  const body = raw.slice(1, -1);
  const bytes: number[] = [];
  const encoder = new TextEncoder();
  for (let i = 0; i < body.length; i++) {
    const ch = body[i];
    if (ch !== "\\" || i === body.length - 1) {
      for (const b of encoder.encode(ch)) bytes.push(b);
      continue;
    }
    const next = body[++i];
    if (next >= "0" && next <= "7") {
      let oct = next;
      while (oct.length < 3 && i + 1 < body.length && body[i + 1] >= "0" && body[i + 1] <= "7") oct += body[++i];
      bytes.push(parseInt(oct, 8) & 0xff);
    } else if (next === "n") bytes.push(10);
    else if (next === "t") bytes.push(9);
    else if (next === "r") bytes.push(13);
    else for (const b of encoder.encode(next)) bytes.push(b);
  }
  try {
    return new TextDecoder("utf-8", { fatal: false }).decode(new Uint8Array(bytes));
  } catch {
    return body;
  }
}

/** Ruta de una cabecera `---`/`+++`: sin marca de tiempo tras tabulador ni comillas. */
function headerPath(raw: string): string | null {
  let value = raw;
  const tab = value.indexOf("\t");
  if (tab >= 0) value = value.slice(0, tab);
  value = unquote(value.trimEnd());
  return value === DEV_NULL ? null : value;
}

function stripPrefix(path: string | null, prefix: "a/" | "b/"): string | null {
  return path !== null && path.startsWith(prefix) ? path.slice(2) : path;
}

/** `diff --git a/x b/y`: rutas (aproximadas) para archivos sin lineas ---/+++ (binarios, modo, renombre puro). */
function gitHeaderPaths(rest: string): { a: string | null; b: string | null } {
  // Caso habitual a/X b/X (misma ruta, admite espacios): longitud exacta.
  if (rest.startsWith("a/") && (rest.length - 5) % 2 === 0) {
    const n = (rest.length - 5) / 2;
    const left = rest.slice(2, 2 + n);
    if (rest.slice(2 + n, 5 + n) === " b/" && rest.slice(5 + n) === left) return { a: left, b: left };
  }
  if (rest.charCodeAt(0) === 34) {
    // Entre comillas: "a/x" "b/y"
    const mid = rest.indexOf('" "b/');
    if (mid > 0) return { a: stripPrefix(unquote(rest.slice(0, mid + 1)), "a/"), b: stripPrefix(unquote(rest.slice(mid + 2)), "b/") };
  }
  const split = rest.indexOf(" b/");
  if (split > 0) return { a: stripPrefix(unquote(rest.slice(0, split)), "a/"), b: stripPrefix(unquote(rest.slice(split + 1)), "b/") };
  return { a: null, b: null };
}

/**
 * Rutas de `Binary files X and Y differ`. Si una ruta contiene « and » se prefiere el
 * corte en el que ambas rutas coinciden (sin prefijos a/ b/); si ninguno coincide, el primero.
 */
function binaryPaths(line: string): { a: string | null; b: string | null } | null {
  if (!line.startsWith("Binary files ") || !line.endsWith(" differ")) return null;
  const body = line.slice(13, -7);
  let first: { a: string | null; b: string | null } | null = null;
  // Tope de intentos: una linea patologica con miles de « and » no debe volverse cuadratica.
  for (let sep = body.indexOf(" and "), tries = 0; sep > 0 && tries < 32; sep = body.indexOf(" and ", sep + 1), tries++) {
    const a = stripPrefix(headerPath(body.slice(0, sep)), "a/");
    const b = stripPrefix(headerPath(body.slice(sep + 5)), "b/");
    if (a !== null && a === b) return { a, b };
    first ??= { a, b };
  }
  return first;
}

function finalizeDraft(draft: FileDraft): DiffFile {
  const { file } = draft;
  let oldPath = draft.sawOld ? file.oldPath : draft.gitOld;
  let newPath = draft.sawNew ? file.newPath : draft.gitNew;
  if (draft.renameFrom !== null) oldPath = draft.renameFrom;
  if (draft.renameTo !== null) newPath = draft.renameTo;
  if (draft.isNew && !draft.sawOld) oldPath = null;
  if (draft.isDeleted && !draft.sawNew) newPath = null;
  file.oldPath = oldPath;
  file.newPath = newPath;
  if (draft.renameFrom !== null || draft.renameTo !== null) file.status = "R";
  else if (draft.isNew || (oldPath === null && newPath !== null)) file.status = "A";
  else if (draft.isDeleted || (newPath === null && oldPath !== null)) file.status = "D";
  else file.status = "M";
  file.path = newPath ?? oldPath ?? "";
  let additions = 0;
  let deletions = 0;
  for (const hunk of file.hunks) {
    additions += hunk.additions;
    deletions += hunk.deletions;
  }
  file.additions = additions;
  file.deletions = deletions;
  return file;
}

export function parseUnifiedDiff(input: string | null | undefined): ParsedDiff {
  if (typeof input !== "string" || input.length === 0) return { files: [], additions: 0, deletions: 0, malformed: false };
  try {
    return parseUnsafe(input);
  } catch {
    // Defensa en profundidad: el parser no debe lanzar jamas.
    return { files: [], additions: 0, deletions: 0, malformed: true };
  }
}

function parseUnsafe(input: string): ParsedDiff {
  const lines = input.split("\n");
  // Un diff terminado en salto de linea produce un ultimo elemento vacio espurio.
  if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  const total = lines.length;

  const drafts: FileDraft[] = [];
  let draft = null as FileDraft | null;
  let hunk = null as DiffHunk | null;
  let oldRemaining = 0;
  let newRemaining = 0;
  let oldNo = 0;
  let newNo = 0;
  let globalMalformed = false;

  const closeHunk = (): void => {
    if (hunk && (oldRemaining !== 0 || newRemaining !== 0)) {
      hunk.malformed = true;
      if (draft) draft.file.malformed = true;
    }
    hunk = null;
  };
  const startDraft = (git: boolean): FileDraft => {
    closeHunk();
    const created = newDraft(git);
    drafts.push(created);
    draft = created;
    return created;
  };

  for (let i = 0; i < total; i++) {
    let line = lines[i];
    if (line.length > 0 && line.charCodeAt(line.length - 1) === 13) line = line.slice(0, -1);
    const first = line.length > 0 ? line.charCodeAt(0) : -1;

    // --- Cuerpo de un hunk ---
    if (hunk) {
      const h: DiffHunk = hunk;
      if (first === 92 /* \ */) {
        const last = h.lines[h.lines.length - 1];
        if (last) last.noNewline = true;
        continue;
      }
      const exhausted = oldRemaining <= 0 && newRemaining <= 0;
      let bodyLike = first === 32 || first === 43 || first === 45 || (first === -1 && !exhausted);
      if (bodyLike && first === 45 && line.startsWith("--- ") && i + 1 < total && lines[i + 1].startsWith("+++ ")) {
        if (exhausted) {
          // Ya se cumplieron los contadores: solo se sigue si no parece cabecera de archivo.
          bodyLike = false;
        } else if (i + 2 < total && lines[i + 2].startsWith("@@ ") && !(oldRemaining === 1 && newRemaining === 1)) {
          // Hunk truncado (contadores de mas, habitual en parches de un modelo) seguido de
          // `--- X` / `+++ Y` / `@@`: es la cabecera del archivo siguiente. Solo se lee como
          // cuerpo (`-- X`, `++ Y`) si esas dos lineas completan exactamente los contadores.
          bodyLike = false;
        }
      }
      if (bodyLike) {
        const entry: DiffLine =
          first === 43
            ? { kind: "add", oldNo: null, newNo: newNo++, text: line.slice(1) }
            : first === 45
              ? { kind: "del", oldNo: oldNo++, newNo: null, text: line.slice(1) }
              : { kind: "ctx", oldNo: oldNo++, newNo: newNo++, text: line.slice(1) };
        if (entry.kind === "add") {
          newRemaining--;
          h.additions++;
        } else if (entry.kind === "del") {
          oldRemaining--;
          h.deletions++;
        } else {
          oldRemaining--;
          newRemaining--;
        }
        if (oldRemaining < 0 || newRemaining < 0) {
          // Mas lineas de las declaradas.
          h.malformed = true;
          if (draft) draft.file.malformed = true;
          if (oldRemaining < 0) oldRemaining = 0;
          if (newRemaining < 0) newRemaining = 0;
        }
        h.lines.push(entry);
        continue;
      }
      closeHunk();
      // cae al analisis de cabeceras con esta misma linea
    }

    // --- Cabeceras ---
    if (first === 100 /* d */ && line.startsWith("diff --git ")) {
      const d = startDraft(true);
      const paths = gitHeaderPaths(line.slice(11));
      d.gitOld = paths.a;
      d.gitNew = paths.b;
      continue;
    }
    if (first === 64 /* @ */ && line.startsWith("@@")) {
      const m = HUNK_RE.exec(line);
      if (!m) {
        // `@@@` (diff combinado) o cabecera rota.
        globalMalformed = true;
        if (draft) draft.file.malformed = true;
        continue;
      }
      let current = draft;
      if (!current) {
        current = startDraft(false);
        current.file.malformed = true;
        globalMalformed = true;
      }
      const oldStart = Number(m[1]);
      const oldLines = m[2] === undefined ? 1 : Number(m[2]);
      const newStart = Number(m[3]);
      const newLines = m[4] === undefined ? 1 : Number(m[4]);
      const created: DiffHunk = {
        header: line,
        oldStart,
        oldLines,
        newStart,
        newLines,
        section: m[5] ?? "",
        lines: [],
        additions: 0,
        deletions: 0,
        malformed: false,
      };
      current.file.hunks.push(created);
      hunk = created;
      oldRemaining = oldLines;
      newRemaining = newLines;
      oldNo = oldStart;
      newNo = newStart;
      continue;
    }
    if (first === 45 /* - */ && line.startsWith("--- ")) {
      if (i + 1 < total && lines[i + 1].startsWith("+++ ")) {
        let current = draft;
        if (!current || current.sawOld || current.file.hunks.length > 0) current = startDraft(false);
        current.sawOld = true;
        current.file.oldPath = headerPath(line.slice(4));
        continue;
      }
      continue;
    }
    if (first === 43 /* + */ && line.startsWith("+++ ")) {
      const current = draft;
      if (current && current.sawOld && !current.sawNew) {
        current.sawNew = true;
        current.file.newPath = headerPath(line.slice(4));
        // Quita los prefijos a/ b/ solo si el diff los usa de forma coherente.
        const o = current.file.oldPath;
        const n = current.file.newPath;
        const oldPref = o === null || o.startsWith("a/");
        const newPref = n === null || n.startsWith("b/");
        if (current.git || (oldPref && newPref && (o !== null || n !== null))) {
          current.file.oldPath = stripPrefix(o, "a/");
          current.file.newPath = stripPrefix(n, "b/");
        }
      }
      continue;
    }
    if (first === 66 /* B */ && line.startsWith("Binary files ") && line.endsWith(" differ") && !(draft && draft.git && !draft.file.binary && draft.file.hunks.length === 0)) {
      // Binario fuera de git: `Binary files X and Y differ`.
      const paths = binaryPaths(line);
      const created = startDraft(false);
      created.file.binary = true;
      created.sawOld = created.sawNew = true;
      if (paths) {
        created.file.oldPath = paths.a;
        created.file.newPath = paths.b;
      }
      continue;
    }
    if (!draft) continue; // prefacio o texto ajeno antes del primer archivo
    const d = draft;
    if (!d.git) continue;
    if (first === 110 /* n */ && line.startsWith("new file mode")) d.isNew = true;
    else if (first === 100 && line.startsWith("deleted file mode")) d.isDeleted = true;
    else if (first === 114 /* r */ && line.startsWith("rename from ")) d.renameFrom = unquote(line.slice(12));
    else if (first === 114 && line.startsWith("rename to ")) d.renameTo = unquote(line.slice(10));
    else if (first === 66 /* B */ && line.startsWith("Binary files ")) {
      d.file.binary = true;
      // `Binary files /dev/null and b/x differ` => alta; `... a/x and /dev/null differ` => baja.
      if (line.startsWith("Binary files /dev/null and ")) d.isNew = true;
      else if (line.endsWith(" and /dev/null differ")) d.isDeleted = true;
      // Cabecera `diff --git` que no se pudo partir (p. ej. comillas mixtas): rutas de esta linea.
      if (d.gitOld === null && d.gitNew === null && !d.sawOld && !d.sawNew) {
        const paths = binaryPaths(line);
        if (paths) {
          d.gitOld = paths.a;
          d.gitNew = paths.b;
        }
      }
    } else if (first === 71 /* G */ && line.startsWith("GIT binary patch")) d.file.binary = true;
  }
  closeHunk();

  // Binarios fuera de git: `Binary files a and b differ` sin `diff --git`.
  const files: DiffFile[] = [];
  let additions = 0;
  let deletions = 0;
  let malformed = globalMalformed;
  for (const entry of drafts) {
    const file = finalizeDraft(entry);
    additions += file.additions;
    deletions += file.deletions;
    if (file.malformed) malformed = true;
    files.push(file);
  }
  return { files, additions, deletions, malformed };
}

const FNV_OFFSET = 0xcbf29ce484222325n;
const FNV_PRIME = 0x100000001b3n;

/**
 * Huella FNV-1a de 64 bits del bloque tal como se muestra (signo + texto, unido por LF,
 * sobre UTF-8). El servidor calcula la misma huella con su agrupacion de bloques y rechaza
 * la reversion parcial si el bloque ya no coincide con el que vio el usuario.
 */
export function hunkFingerprint(hunk: Pick<DiffHunk, "lines">): string {
  const sign: Record<DiffLineKind, string> = { add: "+", del: "-", ctx: " " };
  const bytes = new TextEncoder().encode(hunk.lines.map((line) => sign[line.kind] + line.text).join("\n"));
  let value = FNV_OFFSET;
  for (const byte of bytes) value = BigInt.asUintN(64, (value ^ BigInt(byte)) * FNV_PRIME);
  return value.toString(16).padStart(16, "0");
}
