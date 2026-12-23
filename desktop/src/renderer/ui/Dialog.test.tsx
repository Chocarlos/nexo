import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { Button, ConfirmDialog, Dialog, DialogBody, DialogFooter } from "./index";

beforeAll(() => setLanguage("es"));
afterEach(cleanup);

function Plain({ onClosed }: { onClosed?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onPress={() => setOpen(true)}>Abrir</Button>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) onClosed?.();
        }}
        title="Detalles"
      >
        <DialogBody>
          <input aria-label="Nombre" />
        </DialogBody>
        <DialogFooter>
          <Button>Guardar</Button>
        </DialogFooter>
      </Dialog>
    </>
  );
}

describe("Dialog", () => {
  it("abre con scrim y panel, titulo accesible, y la X cierra", async () => {
    const onClosed = vi.fn();
    render(<Plain onClosed={onClosed} />);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Abrir" }));

    const dialog = await screen.findByRole("dialog", { name: "Detalles" });
    expect(dialog.closest(".dlg")).not.toBeNull();
    expect(dialog.closest(".scrim")).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Cerrar" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(onClosed).toHaveBeenCalledTimes(1);
  });

  it("Escape cierra el dialogo y devuelve el foco al disparador", async () => {
    render(<Plain />);
    const opener = screen.getByRole("button", { name: "Abrir" });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });

  it("atrapa el foco: Tab desde el ultimo control vuelve dentro del dialogo", async () => {
    render(<Plain />);
    fireEvent.click(screen.getByRole("button", { name: "Abrir" }));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    const save = screen.getByRole("button", { name: "Guardar" });
    save.focus();
    expect(document.activeElement).toBe(save);
    fireEvent.keyDown(save, { key: "Tab" });
    // FocusScope envuelve: desde el ultimo tabulable vuelve al primero (la X de la cabecera).
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cerrar" })));
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("el contenido de fondo queda inerte para lectores (aria-hidden) mientras esta abierto", async () => {
    render(<Plain />);
    fireEvent.click(screen.getByRole("button", { name: "Abrir" }));
    await screen.findByRole("dialog");
    expect(screen.queryByRole("button", { name: "Abrir" })).toBeNull();
    expect(screen.getByRole("button", { name: "Abrir", hidden: true })).toBeTruthy();
  });
});

describe("ConfirmDialog", () => {
  function Harness({ onConfirm, danger, confirmText }: { onConfirm: () => void; danger?: boolean; confirmText?: string }) {
    const [open, setOpen] = useState(true);
    return (
      <>
        <span data-testid="state">{open ? "abierto" : "cerrado"}</span>
        <ConfirmDialog
          open={open}
          onOpenChange={setOpen}
          title="Revertir el turno"
          confirmLabel="Revertir"
          danger={danger}
          confirmText={confirmText}
          onConfirm={onConfirm}
        >
          Se desharan los cambios de este turno.
        </ConfirmDialog>
      </>
    );
  }

  it("alertdialog con cuerpo, Cancelar cierra sin confirmar", async () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} />);
    const dialog = await screen.findByRole("alertdialog", { name: "Revertir el turno" });
    expect(dialog.textContent).toContain("Se desharan los cambios de este turno.");
    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("cerrado"));
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("Confirmar llama onConfirm y cierra", async () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} />);
    await screen.findByRole("alertdialog");
    fireEvent.click(screen.getByRole("button", { name: "Revertir" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("cerrado"));
  });

  it("danger usa el boton rojo y enfoca Cancelar", async () => {
    render(<Harness onConfirm={() => undefined} danger />);
    await screen.findByRole("alertdialog");
    expect(screen.getByRole("button", { name: "Revertir" }).className).toBe("btn danger pri");
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancelar" })));
  });

  it("con texto de confirmacion el boton queda deshabilitado hasta teclearlo exacto", async () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} danger confirmText="revertir" />);
    await screen.findByRole("alertdialog");
    const confirm = screen.getByRole("button", { name: "Revertir" }) as HTMLButtonElement;
    const field = screen.getByRole("textbox") as HTMLInputElement;
    expect(screen.getByText("Escribe «revertir» para confirmar")).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(confirm.disabled).toBe(true);

    fireEvent.click(confirm);
    expect(onConfirm).not.toHaveBeenCalled();

    fireEvent.change(field, { target: { value: "reve" } });
    expect((screen.getByRole("button", { name: "Revertir" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(field, { target: { value: "revertir" } });
    expect((screen.getByRole("button", { name: "Revertir" }) as HTMLButtonElement).disabled).toBe(false);

    fireEvent.keyDown(field, { key: "Enter" });
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("cerrado"));
  });

  it("un doble clic antes de desmontar confirma una sola vez", async () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} />);
    await screen.findByRole("alertdialog");
    const confirm = screen.getByRole("button", { name: "Revertir" });
    // Ambos eventos en el mismo act: el dialogo sigue montado entre uno y otro, como durante
    // la animacion de salida en un navegador real.
    act(() => {
      fireEvent.click(confirm);
      fireEvent.click(confirm);
    });
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("cerrado"));
  });

  it("Escape cierra sin confirmar", async () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} danger />);
    await screen.findByRole("alertdialog");
    await waitFor(() => expect(document.activeElement?.closest("[role=alertdialog]")).not.toBeNull());
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("cerrado"));
    expect(onConfirm).not.toHaveBeenCalled();
  });
});
