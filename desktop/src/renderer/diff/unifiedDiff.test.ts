import { describe, expect, it } from "vitest";
import { hunkFingerprint, parseUnifiedDiff } from "./unifiedDiff";

const GIT_MODIFY = `diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,4 +1,5 @@ def main():
 import os
-print("hola")
+print("hola mundo")
+print("adios")
 x = 1
 y = 2
@@ -20,2 +21,2 @@
 fin
-viejo
+nuevo
`;

describe("parseUnifiedDiff", () => {
  it("devuelve un resultado vacio para entrada vacia o nula", () => {
    for (const input of [null, undefined, ""]) {
      expect(parseUnifiedDiff(input)).toEqual({ files: [], additions: 0, deletions: 0, malformed: false });
    }
  });

  it("parsea un diff git con varios hunks, numeros de linea y contadores", () => {
    const parsed = parseUnifiedDiff(GIT_MODIFY);
    expect(parsed.malformed).toBe(false);
    expect(parsed.files).toHaveLength(1);
    const file = parsed.files[0];
    expect(file).toMatchObject({ path: "src/app.py", oldPath: "src/app.py", newPath: "src/app.py", status: "M", additions: 3, deletions: 2, binary: false });
    expect(parsed.additions).toBe(3);
    expect(parsed.deletions).toBe(2);
    expect(file.hunks).toHaveLength(2);
    const [h1, h2] = file.hunks;
    expect(h1).toMatchObject({ oldStart: 1, oldLines: 4, newStart: 1, newLines: 5, section: "def main():", additions: 2, deletions: 1 });
    expect(h1.lines.map((l) => [l.kind, l.oldNo, l.newNo, l.text])).toEqual([
      ["ctx", 1, 1, "import os"],
      ["del", 2, null, 'print("hola")'],
      ["add", null, 2, 'print("hola mundo")'],
      ["add", null, 3, 'print("adios")'],
      ["ctx", 3, 4, "x = 1"],
      ["ctx", 4, 5, "y = 2"],
    ]);
    expect(h2.lines[0]).toMatchObject({ kind: "ctx", oldNo: 20, newNo: 21 });
    expect(h2.lines[2]).toMatchObject({ kind: "add", oldNo: null, newNo: 22 });
  });

  it("detecta altas y bajas con /dev/null y por las lineas new/deleted file mode", () => {
    const parsed = parseUnifiedDiff(`diff --git a/nuevo.txt b/nuevo.txt
new file mode 100644
index 0000000..e69de29
--- /dev/null
+++ b/nuevo.txt
@@ -0,0 +1,2 @@
+uno
+dos
diff --git a/viejo.txt b/viejo.txt
deleted file mode 100644
index e69de29..0000000
--- a/viejo.txt
+++ /dev/null
@@ -1 +0,0 @@
-adios
`);
    expect(parsed.files.map((f) => [f.path, f.status, f.additions, f.deletions])).toEqual([
      ["nuevo.txt", "A", 2, 0],
      ["viejo.txt", "D", 0, 1],
    ]);
    expect(parsed.files[0].oldPath).toBeNull();
    expect(parsed.files[1].newPath).toBeNull();
  });

  it("detecta renombres puros y con cambios", () => {
    const parsed = parseUnifiedDiff(`diff --git a/a.txt b/dir/b.txt
similarity index 100%
rename from a.txt
rename to dir/b.txt
diff --git a/c.txt b/d.txt
similarity index 80%
rename from c.txt
rename to d.txt
index 1..2 100644
--- a/c.txt
+++ b/d.txt
@@ -1 +1 @@
-x
+y
`);
    expect(parsed.files).toHaveLength(2);
    expect(parsed.files[0]).toMatchObject({ status: "R", oldPath: "a.txt", newPath: "dir/b.txt", path: "dir/b.txt", hunks: [] });
    expect(parsed.files[1]).toMatchObject({ status: "R", oldPath: "c.txt", newPath: "d.txt", additions: 1, deletions: 1 });
  });

  it("marca los binarios (git y no-git) sin hunks", () => {
    const parsed = parseUnifiedDiff(`diff --git a/img.png b/img.png
index 1..2 100644
Binary files a/img.png and b/img.png differ
diff --git a/nuevo.bin b/nuevo.bin
new file mode 100644
Binary files /dev/null and b/nuevo.bin differ
Binary files a/otro.dat and b/otro.dat differ
`);
    expect(parsed.files.map((f) => [f.path, f.status, f.binary, f.hunks.length])).toEqual([
      ["img.png", "M", true, 0],
      ["nuevo.bin", "A", true, 0],
      ["otro.dat", "M", true, 0],
    ]);
    expect(parsed.malformed).toBe(false);
  });

  it("parsea un diff no-git con varios archivos y marcas de tiempo", () => {
    const parsed = parseUnifiedDiff(`--- uno.txt\t2024-01-01 10:00:00
+++ uno.txt\t2024-01-02 10:00:00
@@ -1,2 +1,2 @@
 a
-b
+c
--- /dev/null
+++ dos.txt
@@ -0,0 +1 @@
+hola
`);
    expect(parsed.files.map((f) => [f.path, f.status, f.additions, f.deletions])).toEqual([
      ["uno.txt", "M", 1, 1],
      ["dos.txt", "A", 1, 0],
    ]);
  });

  it("quita los prefijos a/ b/ en diffs no-git que los usan y respeta rutas con espacios y comillas", () => {
    const parsed = parseUnifiedDiff(`--- a/x.txt
+++ b/x.txt
@@ -1 +1 @@
-a
+b
diff --git "a/\\303\\241 b.txt" "b/\\303\\241 b.txt"
--- "a/\\303\\241 b.txt"
+++ "b/\\303\\241 b.txt"
@@ -1 +1 @@
-a
+b
diff --git a/con espacio.txt b/con espacio.txt
Binary files a/con espacio.txt and b/con espacio.txt differ
`);
    expect(parsed.files.map((f) => f.path)).toEqual(["x.txt", "á b.txt", "con espacio.txt"]);
  });

  it("conserva el marcador de falta de salto de linea sin contarlo como linea", () => {
    const parsed = parseUnifiedDiff(`diff --git a/f b/f
--- a/f
+++ b/f
@@ -1 +1 @@
-uno
\\ No newline at end of file
+dos
\\ No newline at end of file
`);
    const hunk = parsed.files[0].hunks[0];
    expect(hunk.lines).toHaveLength(2);
    expect(hunk.lines[0].noNewline).toBe(true);
    expect(hunk.lines[1].noNewline).toBe(true);
    expect(parsed.malformed).toBe(false);
  });

  it("no confunde un borrado de '-- x' o un alta de '++ x' con cabeceras de archivo", () => {
    const parsed = parseUnifiedDiff(`diff --git a/f.sql b/f.sql
--- a/f.sql
+++ b/f.sql
@@ -1,2 +1,2 @@
--- viejo comentario
+++ nuevo comentario
 fin
`);
    expect(parsed.files).toHaveLength(1);
    const hunk = parsed.files[0].hunks[0];
    expect(hunk.deletions).toBe(1);
    expect(hunk.additions).toBe(1);
    expect(hunk.lines[0].text).toBe("-- viejo comentario");
    expect(parsed.malformed).toBe(false);
  });

  it("acepta CRLF y lineas de contexto vacias sin espacio", () => {
    const parsed = parseUnifiedDiff("--- a.txt\r\n+++ a.txt\r\n@@ -1,3 +1,3 @@\r\n uno\r\n\r\n-tres\r\n+cuatro\r\n");
    const hunk = parsed.files[0].hunks[0];
    expect(hunk.lines.map((l) => [l.kind, l.text])).toEqual([
      ["ctx", "uno"],
      ["ctx", ""],
      ["del", "tres"],
      ["add", "cuatro"],
    ]);
    expect(parsed.malformed).toBe(false);
  });

  it("ignora el prefacio y el texto ajeno alrededor del diff", () => {
    const parsed = parseUnifiedDiff(`commit abc\nAutor: yo\n\n    mensaje\n\ndiff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n\nfin del texto\n`);
    expect(parsed.files).toHaveLength(1);
    expect(parsed.malformed).toBe(false);
    expect(parsed.additions).toBe(1);
  });

  it("marca malformed un hunk truncado pero conserva las lineas leidas", () => {
    const parsed = parseUnifiedDiff(`diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,5 +1,5 @@\n uno\n-dos\n+tres\n`);
    expect(parsed.malformed).toBe(true);
    expect(parsed.files[0].malformed).toBe(true);
    expect(parsed.files[0].hunks[0].malformed).toBe(true);
    expect(parsed.files[0].hunks[0].lines).toHaveLength(3);
  });

  it("acepta contadores incorrectos (mas lineas de las declaradas) y marca malformed", () => {
    const parsed = parseUnifiedDiff(`--- a.txt\n+++ a.txt\n@@ -1,1 +1,1 @@\n-uno\n+dos\n+tres\n+cuatro\n`);
    expect(parsed.files[0].hunks[0].lines).toHaveLength(4);
    expect(parsed.files[0].additions).toBe(3);
    expect(parsed.malformed).toBe(true);
  });

  it("un hunk truncado no se traga la cabecera del archivo siguiente en un diff no-git", () => {
    const parsed = parseUnifiedDiff(`--- a/x\n+++ b/x\n@@ -1,5 +1,5 @@\n a\n-b\n+c\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-q\n+r\n`);
    expect(parsed.files.map((f) => [f.path, f.additions, f.deletions, f.malformed])).toEqual([
      ["x", 1, 1, true],
      ["y", 1, 1, false],
    ]);
    expect(parsed.files[0].hunks[0].lines.map((l) => l.text)).toEqual(["a", "b", "c"]);
    // Si `-- X` / `++ Y` completan exactamente los contadores, siguen siendo cuerpo.
    const exact = parseUnifiedDiff(`--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n a\n--- a/y\n+++ b/y\n@@ -9 +9 @@\n-q\n+r\n`);
    expect(exact.files).toHaveLength(1);
    expect(exact.malformed).toBe(false);
    expect(exact.files[0].hunks[0].lines.map((l) => [l.kind, l.text])).toEqual([
      ["ctx", "a"],
      ["del", "-- a/y"],
      ["add", "++ b/y"],
    ]);
  });

  it("rutas de binarios con ' and ' y cabecera git con comillas mixtas", () => {
    const plain = parseUnifiedDiff("Binary files a/rock and roll.png and b/rock and roll.png differ\n");
    expect(plain.files[0]).toMatchObject({ path: "rock and roll.png", oldPath: "rock and roll.png", binary: true });
    const mixed = parseUnifiedDiff(`diff --git a/x.png "b/\\303\\261.png"\nBinary files a/x.png and "b/\\303\\261.png" differ\n`);
    expect(mixed.files[0]).toMatchObject({ path: "ñ.png", oldPath: "x.png", binary: true });
  });

  it("no lanza con basura y crea un archivo sintetico si hay un hunk sin cabeceras", () => {
    expect(() => parseUnifiedDiff("\u0000\u0001 basura\n@@ roto @@\n@@@ -1 -1 +1 @@@\n+++ \n--- \n")).not.toThrow();
    const orphan = parseUnifiedDiff("@@ -1 +1 @@\n-a\n+b\n");
    expect(orphan.files).toHaveLength(1);
    expect(orphan.files[0].path).toBe("");
    expect(orphan.malformed).toBe(true);
    const garbage = parseUnifiedDiff("hola\nesto no es un diff\n\n\n");
    expect(garbage).toEqual({ files: [], additions: 0, deletions: 0, malformed: false });
  });

  it("no lanza con entradas aleatorias de caracteres de diff", () => {
    const alphabet = ["+", "-", " ", "@@ -1,2 +1,2 @@", "diff --git a/x b/x", "--- a/x", "+++ b/x", "\\ No newline at end of file", "Binary files a and b differ", "\n", "\n", "x"];
    let seed = 42;
    const next = () => (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;
    for (let n = 0; n < 200; n++) {
      let text = "";
      const len = Math.floor(next() * 60);
      for (let i = 0; i < len; i++) text += alphabet[Math.floor(next() * alphabet.length)];
      expect(() => parseUnifiedDiff(text)).not.toThrow();
    }
  });

  it("parsea 50 000 lineas en menos de 200 ms", () => {
    const body: string[] = ["diff --git a/grande.txt b/grande.txt", "--- a/grande.txt", "+++ b/grande.txt", "@@ -1,50000 +1,50000 @@"];
    for (let i = 0; i < 50_000; i++) body.push(i % 5 === 0 ? `-linea ${i}` : i % 5 === 1 ? `+linea ${i}` : ` linea ${i}`);
    // Ajusta los contadores a las lineas reales.
    let del = 0;
    let add = 0;
    let ctx = 0;
    for (const l of body.slice(4)) (l[0] === "-" ? del++ : l[0] === "+" ? add++ : ctx++);
    body[3] = `@@ -1,${ctx + del} +1,${ctx + add} @@`;
    const text = body.join("\n");
    // Calentamiento para excluir el coste de JIT del primer uso.
    parseUnifiedDiff(text.slice(0, 2000));
    // Mejor de hasta 3 pasadas: una pausa de GC o un runner de CI cargado no tumba la
    // prueba, pero un parser cuadratico (segundos con 50 000 lineas) falla en las tres.
    let elapsed = Number.POSITIVE_INFINITY;
    let parsed = parseUnifiedDiff("");
    for (let run = 0; run < 3 && elapsed >= 200; run++) {
      const start = performance.now();
      parsed = parseUnifiedDiff(text);
      elapsed = Math.min(elapsed, performance.now() - start);
    }
    expect(parsed.files[0].hunks[0].lines).toHaveLength(50_000);
    expect(parsed.malformed).toBe(false);
    expect(elapsed).toBeLessThan(200);
  });
});

describe("hunkFingerprint", () => {
  it("coincide con la huella del servidor (nexo/patch_hunks.py) para el mismo bloque", () => {
    const parsed = parseUnifiedDiff("--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n a\n-b\n+\u00f1 c\n");
    expect(hunkFingerprint(parsed.files[0].hunks[0])).toBe("ff27b5d4143a7cbd");
  });
});
