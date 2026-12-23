import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { i18n } from "../i18n";
import { ChangesPanel } from "./ChangesPanel";

beforeAll(async () => {
  await i18n.changeLanguage("es");
});
afterEach(cleanup);

const TWO_FILES = `diff --git a/src/uno.ts b/src/uno.ts
--- a/src/uno.ts
+++ b/src/uno.ts
@@ -1,2 +1,2 @@
 igual
-viejo
+nuevo
diff --git a/src/dos.ts b/src/dos.ts
new file mode 100644
--- /dev/null
+++ b/src/dos.ts
@@ -0,0 +1,2 @@
+a
+b
`;

describe("ChangesPanel", () => {
  it("muestra el estado vacio honesto cuando no hay diff ni archivos", () => {
    render(<ChangesPanel diffText={null} />);
    expect(screen.getByRole("heading", { name: "Cambios" })).toBeTruthy();
    expect(screen.getByText("Sin cambios que mostrar")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Archivos modificados" })).toBeNull();
  });

  it("lista los archivos declarados cuando el runtime no entrego el diff, sin inventar contadores", () => {
    render(<ChangesPanel diffText={null} files={["a/x.py", "b/y.py"]} />);
    const list = screen.getByRole("list", { name: "Archivos modificados" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByText("Sin diff disponible")).toBeTruthy();
    expect(screen.getByText("2 archivos")).toBeTruthy();
    expect(screen.queryByText(/^\+\d/u)).toBeNull();
  });

  it("avisa cuando el texto recibido no contiene ningun diff legible", () => {
    render(<ChangesPanel diffText={"esto no es un diff\nsolo texto"} />);
    expect(screen.getByRole("status").textContent).toBe("No se pudo interpretar el diff recibido.");
  });

  it("muestra totales, la lista de archivos y el primer archivo seleccionado", () => {
    render(<ChangesPanel diffText={TWO_FILES} />);
    expect(screen.getByText("2 archivos")).toBeTruthy();
    const list = screen.getByRole("list", { name: "Archivos modificados" });
    const rows = within(list).getAllByRole("button");
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("src/uno.ts");
    expect(rows[0].textContent).toContain("+1");
    expect(rows[0].textContent).toContain("−1");
    expect(rows[0].textContent).toContain("M");
    expect(rows[1].textContent).toContain("A");
    expect(rows[0].getAttribute("aria-current")).toBe("true");
    expect(rows[1].getAttribute("aria-current")).toBeNull();
    // Totales en la cabecera: +3 −1.
    const head = screen.getByRole("heading", { name: "Cambios" }).parentElement as HTMLElement;
    expect(within(head).getByText("+3")).toBeTruthy();
    expect(within(head).getByText("−1")).toBeTruthy();
    expect(screen.getByRole("table", { name: "Diferencias de src/uno.ts" })).toBeTruthy();
  });

  it("cambia el visor al elegir otro archivo", () => {
    render(<ChangesPanel diffText={TWO_FILES} />);
    fireEvent.click(within(screen.getByRole("list", { name: "Archivos modificados" })).getAllByRole("button")[1]);
    expect(screen.getByRole("table", { name: "Diferencias de src/dos.ts" })).toBeTruthy();
    expect(screen.queryByRole("table", { name: "Diferencias de src/uno.ts" })).toBeNull();
    expect(within(screen.getByRole("list", { name: "Archivos modificados" })).getAllByRole("button")[1].getAttribute("aria-current")).toBe("true");
  });

  it("navega la lista con las flechas del teclado", () => {
    render(<ChangesPanel diffText={TWO_FILES} />);
    const rows = within(screen.getByRole("list", { name: "Archivos modificados" })).getAllByRole("button");
    rows[0].focus();
    fireEvent.keyDown(rows[0], { key: "ArrowDown" });
    expect(document.activeElement).toBe(rows[1]);
    expect(screen.getByRole("table", { name: "Diferencias de src/dos.ts" })).toBeTruthy();
    fireEvent.keyDown(rows[1], { key: "ArrowUp" });
    expect(document.activeElement).toBe(rows[0]);
    fireEvent.keyDown(rows[0], { key: "End" });
    expect(document.activeElement).toBe(rows[1]);
  });

  it("sin onRevertTurn muestra la nota y ningun boton de revertir el turno", () => {
    render(<ChangesPanel diffText={TWO_FILES} />);
    expect(screen.getByText("El runtime todavía no expone la reversión de este turno.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Revertir el turno" })).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("pasa los callbacks por archivo y por hunk al visor solo si existen", () => {
    const onRevertHunk = vi.fn();
    const { unmount } = render(<ChangesPanel diffText={TWO_FILES} />);
    expect(screen.queryByRole("button", { name: /bloque/u })).toBeNull();
    expect(screen.queryByRole("button", { name: "Abrir archivo" })).toBeNull();
    unmount();

    render(<ChangesPanel diffText={TWO_FILES} onRevertHunk={onRevertHunk} onOpenFile={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /^Revertir el bloque/u }));
    expect(onRevertHunk).toHaveBeenCalledTimes(1);
    expect(onRevertHunk.mock.calls[0][0].path).toBe("src/uno.ts");
    expect(screen.getByRole("button", { name: "Abrir archivo" })).toBeTruthy();
  });

  describe("revertir el turno", () => {
    it("pide confirmacion, lista los archivos y solo revierte al confirmar", async () => {
      const onRevertTurn = vi.fn().mockResolvedValue(undefined);
      render(<ChangesPanel diffText={TWO_FILES} onRevertTurn={onRevertTurn} />);
      expect(screen.queryByText("El runtime todavía no expone la reversión de este turno.")).toBeNull();
      expect(screen.getByText("Deshace los cambios de 2 archivos de este turno.")).toBeTruthy();

      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const dialog = await screen.findByRole("alertdialog");
      expect(within(dialog).getByRole("heading", { name: "¿Revertir el turno?" })).toBeTruthy();
      expect(within(dialog).getByText("src/uno.ts")).toBeTruthy();
      expect(within(dialog).getByText("src/dos.ts")).toBeTruthy();
      expect(onRevertTurn).not.toHaveBeenCalled();

      // Cancelar no revierte.
      fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
      await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
      expect(onRevertTurn).not.toHaveBeenCalled();

      // Confirmar revierte y cierra.
      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const again = await screen.findByRole("alertdialog");
      fireEvent.click(within(again).getByRole("button", { name: "Revertir el turno" }));
      await waitFor(() => expect(onRevertTurn).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    });

    it("el foco inicial del dialogo cae en Cancelar (accion segura)", async () => {
      render(<ChangesPanel diffText={TWO_FILES} onRevertTurn={vi.fn()} />);
      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const dialog = await screen.findByRole("alertdialog");
      await waitFor(() => expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Cancelar" })));
    });

    it("Escape cierra el dialogo sin revertir", async () => {
      const onRevertTurn = vi.fn();
      render(<ChangesPanel diffText={TWO_FILES} onRevertTurn={onRevertTurn} />);
      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const dialog = await screen.findByRole("alertdialog");
      fireEvent.keyDown(dialog, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
      expect(onRevertTurn).not.toHaveBeenCalled();
    });

    it("si la reversion falla deja el dialogo abierto y muestra el error", async () => {
      const onRevertTurn = vi.fn().mockRejectedValue(new Error("disco bloqueado"));
      render(<ChangesPanel diffText={TWO_FILES} onRevertTurn={onRevertTurn} />);
      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const dialog = await screen.findByRole("alertdialog");
      await act(async () => {
        fireEvent.click(within(dialog).getByRole("button", { name: "Revertir el turno" }));
      });
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toBe("No se pudo revertir el turno: disco bloqueado");
      expect(screen.getByRole("alertdialog")).toBeTruthy();
    });

    it("deshabilita el boton del pie cuando no hay cambios", () => {
      render(<ChangesPanel diffText={null} onRevertTurn={vi.fn()} />);
      expect((screen.getByRole("button", { name: "Revertir el turno" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("recorta la lista de archivos del dialogo con un resumen", async () => {
      const paths = Array.from({ length: 11 }, (_, i) => `src/f${i}.ts`);
      const text = paths.map((p) => `--- a/${p}\n+++ b/${p}\n@@ -1 +1 @@\n-a\n+b\n`).join("");
      render(<ChangesPanel diffText={text} onRevertTurn={vi.fn()} />);
      fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
      const dialog = await screen.findByRole("alertdialog");
      expect(within(dialog).getByText("y 3 archivos más")).toBeTruthy();
      expect(within(dialog).queryByText("src/f10.ts")).toBeNull();
    });
  });

  it("acepta un titulo propio y textos en ingles", async () => {
    await i18n.changeLanguage("en");
    try {
      render(<ChangesPanel diffText={TWO_FILES} title="Turn 4" />);
      expect(screen.getByRole("heading", { name: "Turn 4" })).toBeTruthy();
      expect(screen.getByText("2 files")).toBeTruthy();
      expect(screen.getByText("The runtime does not expose reverting this turn yet.")).toBeTruthy();
    } finally {
      cleanup();
      await i18n.changeLanguage("es");
    }
  });
});
