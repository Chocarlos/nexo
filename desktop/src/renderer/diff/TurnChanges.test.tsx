import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, TurnDetailsEvent } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import type { PatchProposal } from "../store";
import { TurnChanges } from "./TurnChanges";

const details: TurnDetailsEvent = { type: "turn.details", conversation_id: "a", turn_id: "t1", details: {
  mission_mode: "BUILD", context_paths: ["app.py"], risk_class: "FILE_WRITE", risk_reason: "local",
  patch_id: "patch_1", changed_paths: ["app.py"], rollback_available: true,
  diff: "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n", layers: [],
} };
let receive: (event: BridgeEvent) => void;
const runTool = vi.fn();
const cancel = vi.fn();
beforeAll(() => setLanguage("es"));
beforeEach(() => {
  runTool.mockClear(); cancel.mockClear();
  (globalThis as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    runTool, cancel, onEvent: (handler) => { receive = handler; return () => undefined; },
  };
});
afterEach(() => { setLanguage("es"); cleanup(); delete (globalThis as unknown as { nexo?: unknown }).nexo; });

function begin(): string {
  fireEvent.click(screen.getByRole("button", { name: "Revertir el turno" }));
  fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revertir el turno" }));
  expect(runTool).toHaveBeenCalledTimes(1);
  expect(runTool.mock.calls[0].slice(0, 3)).toEqual(["a", "restore_patch", { patch_id: "patch_1" }]);
  return runTool.mock.calls[0][6] as string;
}
function gate(id: string, conversation = "a"): void {
  act(() => receive({ type: "tool.result", conversation_id: conversation, id, name: "restore_patch", turn_id: "tool:restore-1",
    result: { status: "blocked", requires_approval: true, approval_id: "approval-1", confirm_strict: true, confirmation_token: "restore patch_1" } }));
}

describe("restauracion observable por turno", () => {
  it.each(["file", "hunk"])("confirma la seleccion %s y conserva el alcance en el gate", (scope) => {
    render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
    fireEvent.click(screen.getByRole("button", { name: scope === "file" ? "Revertir archivo" : /Revertir el bloque/ }));
    expect(runTool).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revertir selección" }));
    const expected = { patch_id: "patch_1", path: "app.py", ...(scope === "hunk" ? { hunk_index: 0, hunk_fingerprint: "ac46a0efb4f2e494" } : {}) };
    expect(runTool.mock.calls[0][2]).toEqual(expected);
    gate(runTool.mock.calls[0][6]);
    const dialog = screen.getByRole("alertdialog");
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "restore patch_1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Revertir selección" }));
    expect(runTool.mock.calls[1][2]).toEqual(expected);
  });
  it("no envia nada antes de confirmar y pasa solo el token tecleado al gate", () => {
    render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
    expect(runTool).not.toHaveBeenCalled();
    const id = begin();
    gate(id);
    const dialog = screen.getByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "Revertir el turno" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "incorrecto" } });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "restore patch_1" } });
    fireEvent.click(confirm);
    expect(runTool.mock.calls[1].slice(0, 6)).toEqual(["a", "restore_patch", { patch_id: "patch_1" }, "approval-1", "restore patch_1", "tool:restore-1"]);
    expect(cancel).not.toHaveBeenCalled();
    act(() => receive({ type: "tool.result", conversation_id: "a", id: runTool.mock.calls[1][6], name: "restore_patch", result: { status: "ok", output: "Restore aplicado desde snapshot." } }));
    expect(screen.getByText("Cambios revertidos.")).toBeTruthy();
    expect(screen.queryByText("Restore aplicado desde snapshot.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Revertir el turno" })).toBeNull();
  });

  it.each([
    ["hunk_redacted", /censurado/u, /archivo o el turno/u],
    ["hunk_truncated", /recortado/u, /archivo o el turno/u],
    ["hunk_fingerprint_mismatch", /no coincide con el diff/u, /Recarga.*si vuelve a fallar.*archivo o el turno/su],
    ["hash_mismatch_world_moved", /cambiaron después/u, /./u],
  ])("traduce el bloqueo %s del restore y ofrece la alternativa", (reason, text, hint) => {
    render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
    const id = begin();
    act(() => receive({ type: "tool.result", conversation_id: "a", id, name: "restore_patch", result: { status: "failed", output: "", blocked_reason: reason } }));
    const status = screen.getByRole("status", { hidden: true });
    expect(status.textContent).toMatch(text);
    expect(status.textContent).toMatch(hint);
    expect(status.textContent).not.toContain(reason);
  });

  it("un bloqueo desconocido muestra texto generico traducido con el codigo, y un error del bridge no se vuelca crudo", () => {
    render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
    const id = begin();
    act(() => receive({ type: "tool.result", conversation_id: "a", id, name: "restore_patch", result: { status: "blocked", output: "Restore no disponible: raro", blocked_reason: "raro" } }));
    expect(screen.getByRole("status", { hidden: true }).textContent).toBe("No se pudo revertir (raro).");
    act(() => receive({ type: "error", conversation_id: "a", id, message: "RuntimeError: traza interna" }));
    expect(screen.getByRole("status", { hidden: true }).textContent).toBe("No se pudieron revertir los cambios.");
  });

  it("muestra el bloqueo del restore en ingles", () => {
    setLanguage("en");
    render(<TurnChanges conversationId="a" title="Changes" details={details} />);
    fireEvent.click(screen.getByRole("button", { name: "Revert the turn" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revert the turn" }));
    const id = runTool.mock.calls[0][6] as string;
    act(() => receive({ type: "tool.result", conversation_id: "a", id, name: "restore_patch", result: { status: "failed", output: "", blocked_reason: "hunk_redacted" } }));
    expect(screen.getByRole("status", { hidden: true }).textContent).toMatch(/redacted.*revert the file or the whole turn/isu);
    setLanguage("es");
  });

  it("ignora una respuesta ajena y revoca al cancelar una aprobacion propia", () => {
    render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
    const id = begin();
    gate(id, "b");
    gate("otro-request");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    gate(id);
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancelar" }));
    expect(cancel).toHaveBeenCalledWith("a", "tool:restore-1");
    expect(runTool).toHaveBeenCalledTimes(1);
  });

  it("sin snapshot real no ofrece restauracion", () => {
    render(<TurnChanges conversationId="a" title="Cambios" details={{ ...details, details: { ...details.details, rollback_available: false } }} />);
    expect(screen.queryByRole("button", { name: "Revertir el turno" })).toBeNull();
  });

  // Sin boton no siempre significa «el runtime no expone la reversion»: el pie dice el motivo real de cada momento.
  describe("pie sin boton de revertir", () => {
    const NOT_EXPOSED = "El runtime todavía no expone la reversión de este turno.";
    it("sin copia previa lo dice, no afirma que el runtime no revierta", () => {
      render(<TurnChanges conversationId="a" title="Cambios" details={{ ...details, details: { ...details.details, rollback_available: false } }} />);
      expect(screen.getByText("No hay copia previa para revertir este turno.")).toBeTruthy();
      expect(screen.queryByText(NOT_EXPOSED)).toBeNull();
    });

    it("mientras espera la aprobacion o ya se revirtio, explica el estado", () => {
      render(<TurnChanges conversationId="a" title="Cambios" details={details} />);
      const id = begin();
      expect(screen.getAllByText("Revirtiendo…").length).toBeGreaterThan(0);
      gate(id);
      expect(screen.getByText("Esperando tu aprobación para revertir.")).toBeTruthy();
      fireEvent.change(within(screen.getByRole("alertdialog")).getByRole("textbox"), { target: { value: "restore patch_1" } });
      fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revertir el turno" }));
      act(() => receive({ type: "tool.result", conversation_id: "a", id: runTool.mock.calls[1][6], name: "restore_patch", result: { status: "ok", output: "" } }));
      expect(screen.getByText("Este turno ya se revirtió.")).toBeTruthy();
      expect(screen.queryByText(NOT_EXPOSED)).toBeNull();
    });

    it("una propuesta sin aplicar no promete nada que revertir", () => {
      const proposal: PatchProposal = { turnId: "t1", summary: "cambio", diff: "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n", files: ["app.py"], decision: "pending", receivedAt: 1 };
      render(<TurnChanges conversationId="a" title="Cambios" proposal={proposal} />);
      expect(screen.getByText("Es una propuesta sin aplicar: todavía no hay nada que revertir.")).toBeTruthy();
      expect(screen.queryByText(NOT_EXPOSED)).toBeNull();
    });

    it("en inglés usa los mismos estados", () => {
      setLanguage("en");
      render(<TurnChanges conversationId="a" title="Changes" details={{ ...details, details: { ...details.details, rollback_available: false } }} />);
      expect(screen.getByText("There is no prior copy to revert this turn.")).toBeTruthy();
      expect(screen.queryByText("The runtime does not expose reverting this turn yet.")).toBeNull();
    });
  });
});
