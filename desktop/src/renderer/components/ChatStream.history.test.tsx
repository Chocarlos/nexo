import "../i18n";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ChatStreamView } from "./ChatStream";
import type { UserMessage } from "../store";

const message: UserMessage = { kind: "user", id: "history-a:100", text: "latest", createdAt: 100, attachment_refs: [] };
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("exposes count, keyboard button, top-scroll caller and pending guard", () => {
  const loadOlder = vi.fn();
  const history = { more: true, loading: false, error: null, total: 10_000, loaded: 50, loadOlder };
  const view = render(<ChatStreamView messages={[message]} history={history} />);
  expect(screen.getByText("50 de 10000 mensajes guardados")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cargar anteriores" }));
  expect(loadOlder).toHaveBeenCalledTimes(1);
  const log = screen.getByRole("log");
  log.scrollTop = 0;
  fireEvent.scroll(log);
  expect(loadOlder).toHaveBeenCalledTimes(2);
  view.rerender(<ChatStreamView messages={[message]} history={{ ...history, loading: true }} />);
  expect((screen.getByRole("button", { name: "Cargando historial…" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.scroll(log);
  expect(loadOlder).toHaveBeenCalledTimes(2);
});

it("reports page failures without pretending the transcript is complete", () => {
  render(<ChatStreamView messages={[message]} history={{ more: true, loading: false, error: "Cursor obsoleto", total: 10_000, loaded: 50, loadOlder: vi.fn() }} />);
  expect(screen.getByRole("alert").textContent).toContain("Cursor obsoleto");
  expect(screen.getByRole("button", { name: "Cargar anteriores" })).toBeTruthy();
});

it("names the history controls with a supported role instead of an unlabelled div", () => {
  render(<ChatStreamView messages={[message]} history={{ more: true, loading: false, error: null, total: 10_000, loaded: 50, loadOlder: vi.fn() }} />);
  // aria-label sobre un div sin rol no esta soportado (axe aria-prohibited-attr): el grupo expone el nombre.
  const group = screen.getByRole("group", { name: "Historial de la conversación" });
  expect(group.textContent).toContain("50 de 10000 mensajes guardados");
  expect(group.querySelector("button")).not.toBeNull();
});
