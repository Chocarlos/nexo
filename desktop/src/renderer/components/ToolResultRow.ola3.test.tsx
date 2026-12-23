import "../i18n";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ToolResultRow } from "./ToolResultRow";

afterEach(cleanup);

it("muestra argumentos saneados y tiempo medido del runtime", () => {
  render(<ToolResultRow entry={{ name: "read_file", result: { status: "ok", args: { path: "app.py" }, duration_ms: 23, output: "value = 2" } } as never} />);
  fireEvent.click(screen.getByRole("button"));
  expect(screen.getByText("Argumentos")).toBeTruthy();
  expect(screen.getByText(/app.py/)).toBeTruthy();
  expect(screen.getByText("23 ms")).toBeTruthy();
});

it("no inventa duracion para registros antiguos", () => {
  render(<ToolResultRow entry={{ name: "read_file", result: { status: "blocked", duration_ms: null } } as never} />);
  fireEvent.click(screen.getByRole("button"));
  expect(screen.queryByText("Duración medida")).toBeNull();
});

it("anade la ayuda del bloqueo de accion bajo el motivo tecnico", () => {
  render(<ToolResultRow entry={{ name: "write_file", result: { status: "blocked", blocked_reason: "action_effect_ambiguous: write_file a1" } } as never} />);
  fireEvent.click(screen.getByRole("button"));
  expect(screen.getByText("action_effect_ambiguous: write_file a1")).toBeTruthy();
  expect(screen.getByText(/POST \/missions\/<id>\/resume/u)).toBeTruthy();
});
