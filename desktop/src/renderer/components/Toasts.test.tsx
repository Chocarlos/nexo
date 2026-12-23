import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { useNexoStore } from "../store";
import { AUTO_DISMISS_MS, Toasts } from "./Toasts";

beforeEach(() => {
  vi.useFakeTimers();
  useNexoStore.setState({ toasts: [] });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  useNexoStore.setState({ toasts: [] });
});

describe("Toasts", () => {
  it("la region viva existe antes del primer aviso y lo anuncia de forma educada", () => {
    render(<Toasts />);
    const region = screen.getByRole("status");
    expect(region.getAttribute("aria-live")).toBe("polite");
    act(() => useNexoStore.getState().pushToast("error", "Fallo del puente"));
    expect(region.textContent).toContain("Fallo del puente");
  });

  it("se cierra con el boton accesible por nombre", () => {
    useNexoStore.setState({ toasts: [{ id: "t1", kind: "warn", text: "Ocupado" }] });
    render(<Toasts />);
    fireEvent.click(screen.getByRole("button", { name: "Cerrar aviso" }));
    expect(useNexoStore.getState().toasts).toEqual([]);
  });

  it("se descarta solo y pausa el temporizador mientras tiene el foco", () => {
    useNexoStore.setState({ toasts: [{ id: "t1", kind: "info", text: "Hola" }, { id: "t2", kind: "success", text: "Listo" }] });
    render(<Toasts />);
    const buttons = screen.getAllByRole("button", { name: "Cerrar aviso" });
    act(() => buttons[0].focus());
    act(() => { vi.advanceTimersByTime(AUTO_DISMISS_MS + 100); });
    expect(useNexoStore.getState().toasts.map((toast) => toast.id)).toEqual(["t1"]);
    act(() => buttons[0].blur());
    act(() => { vi.advanceTimersByTime(AUTO_DISMISS_MS + 100); });
    expect(useNexoStore.getState().toasts).toEqual([]);
  });
});
