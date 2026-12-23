import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { i18n } from "../i18n";
import { diff } from "../i18n/resources/diff";
import { buildDiffRows, DiffView } from "./DiffView";
import { parseUnifiedDiff, type DiffFile } from "./unifiedDiff";

beforeAll(async () => {
  await i18n.changeLanguage("es");
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function fileOf(text: string): DiffFile {
  return parseUnifiedDiff(text).files[0];
}

const SMALL = `diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1,3 +1,3 @@ def main():
 import os
-print("hola")
+print("adios")
 fin
@@ -10,2 +10,3 @@
 a
+b
 c
`;

/** Un hunk con `lead` lineas de contexto, un cambio, y `trail` lineas de contexto. */
function longContext(lead: number, trail: number): string {
  const body: string[] = [];
  for (let i = 0; i < lead; i++) body.push(` ctx-antes-${i}`);
  body.push("-viejo", "+nuevo");
  for (let i = 0; i < trail; i++) body.push(` ctx-despues-${i}`);
  return `--- a/f.txt\n+++ b/f.txt\n@@ -1,${lead + 1 + trail} +1,${lead + 1 + trail} @@\n${body.join("\n")}\n`;
}

describe("DiffView", () => {
  it("pinta cabecera, contadores, cabeceras de hunk y la rejilla accesible", () => {
    render(<DiffView file={fileOf(SMALL)} />);
    expect(screen.getByText("src/app.py")).toBeTruthy();
    expect(screen.getByText("+2")).toBeTruthy();
    expect(screen.getByText("−1")).toBeTruthy();
    expect(screen.getByText("Modificado")).toBeTruthy();
    const table = screen.getByRole("table", { name: "Diferencias de src/app.py" });
    expect(within(table).getByText("@@ -1,3 +1,3 @@ def main():")).toBeTruthy();
    const rows = within(table).getAllByRole("row");
    // 2 cabeceras de hunk + 4 + 3 lineas
    expect(rows).toHaveLength(9);
    const del = rows.find((r) => r.textContent?.includes('print("hola")'));
    expect(del?.className).toContain("del");
    expect(within(del as HTMLElement).getAllByRole("cell").map((c) => c.textContent)).toEqual(["2", "", "-", 'print("hola")']);
    const add = rows.find((r) => r.textContent?.includes('print("adios")'));
    expect(add?.className).toContain("add");
    expect(within(add as HTMLElement).getAllByRole("cell").map((c) => c.textContent)).toEqual(["", "2", "+", 'print("adios")']);
  });

  it("no pinta ningun boton de accion si no llegan callbacks", () => {
    render(<DiffView file={fileOf(SMALL)} />);
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("pinta y dispara las acciones por archivo y por hunk solo cuando hay callback", () => {
    const file = fileOf(SMALL);
    const onRevertHunk = vi.fn();
    const onStageHunk = vi.fn();
    const onOpenFile = vi.fn();
    const onStageFile = vi.fn();
    const onRevertFile = vi.fn();
    render(<DiffView file={file} onRevertHunk={onRevertHunk} onStageHunk={onStageHunk} onOpenFile={onOpenFile} onStageFile={onStageFile} onRevertFile={onRevertFile} />);

    fireEvent.click(screen.getByRole("button", { name: "Abrir archivo" }));
    fireEvent.click(screen.getByRole("button", { name: "Preparar archivo" }));
    fireEvent.click(screen.getByRole("button", { name: "Revertir archivo" }));
    expect(onOpenFile).toHaveBeenCalledWith(file);
    expect(onStageFile).toHaveBeenCalledWith(file);
    expect(onRevertFile).toHaveBeenCalledWith(file);

    const reverts = screen.getAllByRole("button", { name: /^Revertir el bloque/u });
    const stages = screen.getAllByRole("button", { name: /^Preparar el bloque/u });
    expect(reverts).toHaveLength(2);
    expect(stages).toHaveLength(2);
    fireEvent.click(reverts[1]);
    fireEvent.click(stages[0]);
    expect(onRevertHunk).toHaveBeenCalledWith(file, file.hunks[1], 1);
    expect(onStageHunk).toHaveBeenCalledWith(file, file.hunks[0], 0);
  });

  it("solo pinta el boton cuyo callback llega", () => {
    render(<DiffView file={fileOf(SMALL)} onRevertHunk={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Abrir archivo" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Preparar/u })).toBeNull();
    expect(screen.getAllByRole("button", { name: /^Revertir el bloque/u })).toHaveLength(2);
  });

  it("pliega el contexto largo y lo expande bajo demanda", () => {
    const file = fileOf(longContext(20, 20));
    render(<DiffView file={file} />);
    // 20 antes: se ocultan 17 (quedan 3 pegadas al cambio); igual despues.
    expect(screen.getAllByText("17 líneas sin cambios ocultas")).toHaveLength(2);
    expect(screen.queryByText("ctx-antes-0")).toBeNull();
    expect(screen.getByText("ctx-antes-19")).toBeTruthy();
    expect(screen.getByText("ctx-despues-0")).toBeTruthy();
    expect(screen.queryByText("ctx-despues-19")).toBeNull();

    fireEvent.click(screen.getAllByRole("button", { name: "Expandir" })[0]);
    expect(screen.getByText("ctx-antes-0")).toBeTruthy();
    expect(screen.getAllByText("17 líneas sin cambios ocultas")).toHaveLength(1);
  });

  it("no pliega contexto corto", () => {
    render(<DiffView file={fileOf(longContext(5, 5))} />);
    expect(screen.queryByRole("button", { name: "Expandir" })).toBeNull();
    expect(screen.getByText("ctx-antes-0")).toBeTruthy();
  });

  it("buildDiffRows conserva todas las lineas cuando se expanden los pliegues", () => {
    const file = fileOf(longContext(20, 20));
    const folded = buildDiffRows(file);
    expect(folded.filter((r) => r.type === "fold")).toHaveLength(2);
    const keys = new Set(folded.flatMap((r) => (r.type === "fold" ? [r.key] : [])));
    const open = buildDiffRows(file, keys);
    expect(open.filter((r) => r.type === "line")).toHaveLength(file.hunks[0].lines.length);
  });

  it("muestra notas honestas para binarios, archivos sin contenido y diffs danados", () => {
    const { unmount } = render(<DiffView file={fileOf("diff --git a/i.png b/i.png\nBinary files a/i.png and b/i.png differ\n")} />);
    expect(screen.getByText("Archivo binario: no hay vista previa de los cambios.")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    unmount();

    const rename = fileOf("diff --git a/a.txt b/b.txt\nsimilarity index 100%\nrename from a.txt\nrename to b.txt\n");
    const second = render(<DiffView file={rename} />);
    expect(screen.getByText("Renombrado desde a.txt")).toBeTruthy();
    expect(screen.getByText(/Sin cambios de contenido/u)).toBeTruthy();
    second.unmount();

    render(<DiffView file={fileOf("--- a\n+++ a\n@@ -1,4 +1,4 @@\n x\n-y\n")} />);
    expect(screen.getByRole("note").textContent).toContain("incompleto o dañado");
    expect(screen.getByRole("table")).toBeTruthy();
  });

  it("muestra el marcador de falta de salto de linea", () => {
    render(<DiffView file={fileOf("--- a\n+++ a\n@@ -1 +1 @@\n-x\n\\ No newline at end of file\n+y\n")} />);
    expect(screen.getByText(/Sin salto de línea al final del archivo/u)).toBeTruthy();
  });

  it("la ruta usa direction:rtl para recortar por la izquierda", () => {
    render(<DiffView file={fileOf(SMALL)} />);
    const path = screen.getByText("src/app.py").closest(".dv-path");
    expect(path?.getAttribute("title")).toBe("src/app.py");
    expect(path?.className).toContain("ttl");
  });

  it("es accesible en ingles", async () => {
    await i18n.changeLanguage("en");
    try {
      render(<DiffView file={fileOf(SMALL)} onOpenFile={vi.fn()} />);
      expect(screen.getByRole("button", { name: "Open file" })).toBeTruthy();
      expect(screen.getByRole("table", { name: "Changes in src/app.py" })).toBeTruthy();
    } finally {
      cleanup();
      await i18n.changeLanguage("es");
    }
  });

  describe("virtualizacion", () => {
    function bigDiff(lines: number): string {
      const body: string[] = [];
      for (let i = 0; i < lines; i++) body.push(i % 3 === 0 ? `+linea-${i}` : ` linea-${i}`);
      // Cambios dispersos para que el pliegue no oculte nada: ningun run de contexto largo.
      return `--- a/g.txt\n+++ b/g.txt\n@@ -1,${lines} +1,${lines} @@\n${body.join("\n")}\n`;
    }

    function mockViewport(height: number): void {
      vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
      vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(600);
    }

    it("no virtualiza por debajo del umbral", () => {
      render(<DiffView file={fileOf(bigDiff(200))} />);
      expect(screen.getAllByRole("row")).toHaveLength(201); // 200 lineas + 1 cabecera de hunk
      expect(screen.getByRole("table").getAttribute("aria-rowcount")).toBeNull();
    });

    it("virtualiza un archivo largo y solo monta las filas visibles", () => {
      mockViewport(400);
      render(<DiffView file={fileOf(bigDiff(5000))} />);
      const table = screen.getByRole("table");
      expect(table.getAttribute("aria-rowcount")).toBe("5001");
      const rows = within(table).getAllByRole("row");
      expect(rows.length).toBeGreaterThan(10);
      expect(rows.length).toBeLessThan(80);
      expect(rows[0].getAttribute("aria-rowindex")).toBe("1");
      // La altura total reserva 5000 lineas de 20 px + la cabecera de hunk de 28 px.
      const rowgroup = within(table).getByRole("rowgroup");
      expect(rowgroup.style.height).toBe(`${5000 * 20 + 28}px`);
      // Cada fila tiene altura fija.
      expect((rows[1] as HTMLElement).style.height).toBe("20px");
    });

    it("al desplazar monta otras filas y desmonta las anteriores", () => {
      mockViewport(400);
      render(<DiffView file={fileOf(bigDiff(5000))} />);
      const table = screen.getByRole("table");
      expect(within(table).queryByText("linea-2999")).toBeNull();
      table.scrollTop = 3000 * 20;
      fireEvent.scroll(table);
      expect(within(table).getByText("linea-3000")).toBeTruthy();
      expect(within(table).queryByText("linea-0")).toBeNull();
    });

    it("respeta virtualizeThreshold personalizado", () => {
      mockViewport(400);
      render(<DiffView file={fileOf(bigDiff(100))} virtualizeThreshold={50} />);
      expect(screen.getByRole("table").getAttribute("aria-rowcount")).toBe("101");
    });
  });
});

describe("recursos i18n del area diff", () => {
  const keys = (value: unknown, prefix = ""): string[] =>
    value && typeof value === "object"
      ? Object.entries(value as Record<string, unknown>).flatMap(([k, v]) => keys(v, prefix ? `${prefix}.${k}` : k)).sort()
      : [prefix];

  it("el area diff esta registrada en la instancia i18n de la app (no solo en los tests)", () => {
    expect(i18n.hasResourceBundle("es", "diff")).toBe(true);
    expect(i18n.hasResourceBundle("en", "diff")).toBe(true);
    expect(i18n.getFixedT("en", "diff")("panel.title")).toBe("Changes");
  });

  it("es y en tienen exactamente las mismas claves", () => {
    expect(keys(diff.en)).toEqual(keys(diff.es));
  });
});
