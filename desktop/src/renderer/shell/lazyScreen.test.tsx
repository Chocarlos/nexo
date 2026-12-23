import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { lazyScreen } from "./lazyScreen";

function Hello({ name }: { name: string }) {
  return <p>Hola {name}</p>;
}

/** Un `import()` que se resuelve cuando el test lo decide, o falla las veces que se pida. */
function controlledLoader(failures = 0) {
  let calls = 0;
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const load = vi.fn(async () => {
    calls += 1;
    await gate;
    if (calls <= failures) throw new Error("ChunkLoadError: no se pudo cargar el trozo");
    return { default: Hello };
  });
  return { load, release };
}

// React en desarrollo reenvia el error de render a window ("Uncaught"): se espera y se silencia en estas pruebas.
const swallow = (event: ErrorEvent) => event.preventDefault();
beforeEach(() => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  window.addEventListener("error", swallow);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.removeEventListener("error", swallow); });

describe("lazyScreen: pantalla diferida", () => {
  it("anuncia la carga mientras llega el trozo y despues pinta la pantalla con sus props", async () => {
    const { load, release } = controlledLoader();
    const Screen = lazyScreen(load);
    render(<Screen name="Carlos" />);
    expect(screen.getByRole("status").textContent).toBe("Cargando…");
    expect(screen.queryByText("Hola Carlos")).toBeNull();
    release();
    expect(await screen.findByText("Hola Carlos")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("si el trozo no carga, no tumba el arbol: avisa con role=alert y permite reintentar de verdad", async () => {
    const { load, release } = controlledLoader(1);
    const Screen = lazyScreen(load);
    render(<div><span>armazon</span><Screen name="Ana" /></div>);
    release();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("No se pudo cargar esta pantalla.");
    expect(screen.getByText("armazon")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText("Hola Ana")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(load).toHaveBeenCalledTimes(2); // el reintento vuelve a pedir el trozo, no reutiliza el rechazo
  });

  it("un fallo persistente sigue mostrando el aviso en cada reintento", async () => {
    const { load, release } = controlledLoader(5);
    const Screen = lazyScreen(load);
    render(<Screen name="Ana" />);
    release();
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect((await screen.findByRole("alert")).textContent).toContain("No se pudo cargar esta pantalla.");
  });
});

describe("lazyScreen: superpuesto", () => {
  it("no pinta nada mientras carga (no ocupa sitio) y no anuncia estado de carga", async () => {
    const { load, release } = controlledLoader();
    const Overlay = lazyScreen(load, "overlay");
    const { container } = render(<Overlay name="paleta" />);
    expect(container.innerHTML).toBe("");
    expect(screen.queryByRole("status")).toBeNull();
    release();
    expect(await screen.findByText("Hola paleta")).toBeTruthy();
  });

  it("si falla, lo anuncia sin boton y fuera de la vista, sin romper el resto", async () => {
    const { load, release } = controlledLoader(1);
    const Overlay = lazyScreen(load, "overlay");
    render(<div><span>armazon</span><Overlay name="paleta" /></div>);
    release();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("No se pudo cargar la paleta de comandos.");
    expect(alert.classList.contains("shell-lazy-note")).toBe(true);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("armazon")).toBeTruthy();
  });
});
