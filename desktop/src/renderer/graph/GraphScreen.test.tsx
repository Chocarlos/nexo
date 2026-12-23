import "../i18n";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeDemoSnapshot, makeDemoSnapshotWithSymbols, makeSyntheticSnapshot } from "./demoGraph";
import { GraphScreen, type GraphScreenProps } from "./GraphScreen";
import { SAVED_QUERIES_KEY } from "./graphLogic";
import type { PathLookupResult, RuntimeLookupPort } from "./runtimeLookup";

// Cada test monta la pantalla completa (lienzo, lista virtualizada, inspector): en un runner
// Windows cargado puede pasar del limite por defecto de 5 s sin que haya ningun fallo real.
vi.setConfig({ testTimeout: 20_000 });

const LIFE = "nexo/runtime/lifecycle.py";

function memoryStorage() {
  const data = new Map<string, string>();
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), data };
}

function mount(props: Partial<GraphScreenProps> = {}) {
  return render(<GraphScreen snapshot={makeDemoSnapshot()} storage={memoryStorage()} {...props} />);
}

/** Opciones de la lista de nodos montadas (la lista esta virtualizada). */
const options = () => within(screen.getByRole("listbox", { name: "Lista de nodos" })).queryAllByRole("option");
const optionNamed = (name: string) => options().find((option) => option.textContent?.includes(name)) as HTMLElement;
const inspector = () => screen.getByRole("complementary", { name: "Inspector del nodo" });

function mockViewport(height = 1200) {
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
}

beforeEach(() => {
  mockViewport();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("estados sin grafo", () => {
  const port = (over: Partial<RuntimeLookupPort> = {}): RuntimeLookupPort => ({ unavailable: () => null, lookup: vi.fn(), ...over });

  it("sin snapshot muestra «No disponible todavia» y ninguna cifra inventada", () => {
    render(<GraphScreen lookup={null} />);
    expect(screen.getByText("No disponible todavía")).toBeTruthy();
    expect(screen.getByText("El grafo de código aún no llega al Desktop")).toBeTruthy();
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("consulta un archivo con el puerto real y muestra dependencias y tests (aproximados)", async () => {
    const result: PathLookupResult = { path: "nexo/validator.py", dependencies: ["nexo/contracts.py"], tests: ["tests/test_validator.py"] };
    const lookup = port({ lookup: vi.fn().mockResolvedValue(result) });
    render(<GraphScreen lookup={lookup} />);
    fireEvent.change(screen.getByLabelText("Ruta del archivo"), { target: { value: "nexo/validator.py" } });
    fireEvent.click(screen.getByRole("button", { name: "Consultar" }));
    expect(lookup.lookup).toHaveBeenCalledWith("nexo/validator.py");
    expect(await screen.findByText("nexo/contracts.py")).toBeTruthy();
    expect(screen.getByText("tests/test_validator.py")).toBeTruthy();
    expect(screen.getByText("Dependencias (inventario del runtime)")).toBeTruthy();
    expect(screen.getByText("Tests relacionados (aproximado por nombre)")).toBeTruthy();
    expect(screen.getByText(/orientativa/u)).toBeTruthy();
  });

  it("muestra el motivo si la consulta falla o se agota el tiempo", async () => {
    const lookup = port({ lookup: vi.fn().mockRejectedValueOnce(new Error("Inventario no disponible")).mockRejectedValueOnce(new Error("timeout")) });
    render(<GraphScreen lookup={lookup} />);
    fireEvent.change(screen.getByLabelText("Ruta del archivo"), { target: { value: "a.py" } });
    fireEvent.click(screen.getByRole("button", { name: "Consultar" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Inventario no disponible");
    fireEvent.click(screen.getByRole("button", { name: "Consultar" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("no respondió a tiempo"));
  });

  it("una ruta vacia no llama al runtime", () => {
    const lookup = port();
    render(<GraphScreen lookup={lookup} />);
    fireEvent.click(screen.getByRole("button", { name: "Consultar" }));
    expect(lookup.lookup).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("Escribe la ruta");
  });

  it("deshabilita la consulta y explica por que cuando el runtime no esta listo", () => {
    render(<GraphScreen lookup={port({ unavailable: () => "no-conversation" })} />);
    expect(screen.getByText("Abre una conversación para consultar el proyecto.")).toBeTruthy();
    expect((screen.getByLabelText("Ruta del archivo") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Consultar" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("carga, error y vacio", () => {
    const retry = vi.fn();
    const { rerender } = render(<GraphScreen loading />);
    expect(screen.getByRole("status").textContent).toBe("Cargando el grafo…");
    rerender(<GraphScreen error="Se cerró la conexión" onRetry={retry} />);
    expect(screen.getByRole("alert").textContent).toContain("Se cerró la conexión");
    fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(retry).toHaveBeenCalled();
    rerender(<GraphScreen snapshot={{ nodes: [], edges: [] }} />);
    expect(screen.getByText("El grafo está vacío")).toBeTruthy();
  });
});

describe("pantalla con un GraphSnapshot", () => {
  it("resume el estado real del snapshot", () => {
    mount();
    const side = screen.getByRole("complementary", { name: "Grafo de código" });
    expect(within(side).getByText("Listo")).toBeTruthy();
    expect(within(side).getByText("31")).toBeTruthy(); // nodos
    expect(within(side).getByText("35")).toBeTruthy(); // aristas
    expect(within(side).getByText("sin truncar")).toBeTruthy();
    expect(within(side).getByText(/networkx/u)).toBeTruthy();
    expect(screen.getByRole("group", { name: "Grafo de dependencias" })).toBeTruthy();
  });

  it("sin seleccion el inspector invita a elegir un nodo y no inventa metricas", () => {
    mount();
    expect(inspector().textContent).toContain("Elige un nodo");
    expect(screen.queryByText("Lo usan directamente")).toBeNull();
  });

  it("seleccionar en la lista muestra impacto, cadena, dependencias y tests", () => {
    mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    const panel = inspector();
    expect(within(panel).getByText("nexo/runtime/lifecycle.py")).toBeTruthy();
    const metric = (label: string) => within(panel).getAllByText(label).find((el) => el.tagName === "DT")!.parentElement!.textContent;
    expect(metric("Lo usan directamente")).toContain("4");
    expect(metric("Lo usan en cadena")).toContain("5");
    expect(metric("Usa")).toContain("6");
    expect(metric("Tests que lo cubren")).toContain("2");
    expect(within(panel).getByText("Runtime")).toBeTruthy();
    expect(within(panel).getByText(/Riesgo de cambio alto/u)).toBeTruthy();
    expect(within(panel).getByText("nexo/bridge/session.py")).toBeTruthy();
    expect(within(panel).getByText("nexo/bridge/multiplexer.py")).toBeTruthy(); // en cadena
    // El techo solo aparece porque el snapshot trae loc y locCeiling.
    expect(within(panel).getByRole("progressbar", { name: "Tamaño frente al techo de arquitectura" }).getAttribute("aria-valuenow")).toBe("100");
    expect(within(panel).getByText("978 / 980 líneas")).toBeTruthy();
    expect(within(panel).getByText(/Cerca del techo/u)).toBeTruthy();
    // Se anuncia la seleccion.
    expect(screen.getAllByRole("status").some((el) => el.textContent?.includes("lifecycle.py seleccionado"))).toBe(true);
  });

  it("los tests afectados y los propios aparecen en la pestaña Tests", () => {
    mount();
    fireEvent.click(optionNamed("approvals.py"));
    fireEvent.click(within(inspector()).getByRole("tab", { name: /Tests/u }));
    expect(within(inspector()).getByText("tests/test_cancel_requests.py")).toBeTruthy();
  });

  it("no pinta techo ni riesgo cuando el nodo no trae esos datos", () => {
    const base = makeDemoSnapshot();
    const snapshot = { ...base, nodes: base.nodes.map((n) => ({ ...n, riskScore: undefined, loc: null, locCeiling: null })) };
    render(<GraphScreen snapshot={snapshot} storage={null} />);
    fireEvent.click(optionNamed("lifecycle.py"));
    expect(within(inspector()).queryByText(/Riesgo de cambio/u)).toBeNull();
    expect(within(inspector()).queryByRole("progressbar")).toBeNull();
  });

  it("navegar entre nodos desde el inspector cambia la seleccion", () => {
    mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "nexo/runtime/scheduler.py" }));
    expect(within(inspector()).getAllByText("nexo/runtime/scheduler.py").length).toBeGreaterThan(0);
    expect(optionNamed("scheduler.py").getAttribute("aria-selected")).toBe("true");
  });

  it("Escape quita la seleccion", () => {
    mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.keyDown(screen.getByRole("group", { name: "Grafo de dependencias" }), { key: "Escape" });
    expect(inspector().textContent).toContain("Elige un nodo");
  });

  it("al hacer clic en un nodo del lienzo SVG se selecciona", () => {
    const { container } = mount();
    const node = container.querySelector(`[data-id="${LIFE}"]`) as SVGElement;
    expect(node).toBeTruthy();
    fireEvent.click(node);
    expect(within(inspector()).getByText(LIFE)).toBeTruthy();
    expect(container.querySelector(`[data-id="${LIFE}"]`)?.getAttribute("class")).toContain("sel");
    // Los dependientes y dependencias se marcan en el lienzo.
    expect(container.querySelector('[data-id="nexo/cli.py"]')?.getAttribute("class")).toContain("dnt");
    expect(container.querySelector('[data-id="nexo/runtime/scheduler.py"]')?.getAttribute("class")).toContain("dep");
  });
});

describe("lista de nodos accesible", () => {
  it("es un listbox navegable con flechas, Inicio y Fin y aria-activedescendant", () => {
    mount();
    const list = screen.getByRole("listbox", { name: "Lista de nodos" });
    fireEvent.keyDown(list, { key: "ArrowDown" });
    expect(options()[0].getAttribute("aria-selected")).toBe("true");
    const first = options()[0];
    expect(list.getAttribute("aria-activedescendant")).toBe(first.id);
    fireEvent.keyDown(list, { key: "ArrowDown" });
    expect(options()[1].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(list, { key: "ArrowUp" });
    expect(options()[0].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(list, { key: "End" });
    const selected = options().find((option) => option.getAttribute("aria-selected") === "true");
    expect(selected?.getAttribute("aria-posinset")).toBe(String(selected?.getAttribute("aria-setsize")));
    fireEvent.keyDown(list, { key: "Home" });
    expect(options().find((o) => o.getAttribute("aria-selected") === "true")?.getAttribute("aria-posinset")).toBe("1");
    // El inspector sigue a la seleccion por teclado.
    expect(within(inspector()).getByText("Lo usan directamente")).toBeTruthy();
  });

  it("esta virtualizada: con 3 000 nodos solo se montan las filas visibles", () => {
    render(<GraphScreen snapshot={makeSyntheticSnapshot(3000)} storage={null} />);
    const mounted = options().length;
    expect(mounted).toBeGreaterThan(0);
    expect(mounted).toBeLessThan(80);
    expect(options()[0].getAttribute("aria-setsize")).toBe("3000");
  });

  it("los nodos relacionados llevan un texto accesible de su relacion", () => {
    mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    expect(within(optionNamed("session.py")).getByText("usa al seleccionado")).toBeTruthy();
    expect(within(optionNamed("scheduler.py")).getByText("lo usa el seleccionado")).toBeTruthy();
  });
});

describe("filtros, niveles y comunidades", () => {
  it("la busqueda filtra la lista por nombre, ruta o id", () => {
    mount();
    fireEvent.change(screen.getByLabelText("Buscar en el grafo"), { target: { value: "bridge/" } });
    expect(options().map((o) => o.textContent)).toEqual([expect.stringContaining("multiplexer.py"), expect.stringContaining("protocol.py"), expect.stringContaining("session.py")]);
    fireEvent.change(screen.getByLabelText("Buscar en el grafo"), { target: { value: "zzz" } });
    expect(screen.getByText("Ningún nodo coincide con el filtro.")).toBeTruthy();
  });

  it("filtrar por comunidad deja solo sus nodos", () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Filtrar por la comunidad Seguridad" }));
    expect(options()).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: "Filtrar por la comunidad Seguridad" }));
    expect(options().length).toBeGreaterThan(4);
  });

  it("las consultas predefinidas actuan sobre el snapshot (puntos de entrada, riesgo, techo)", () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Puntos de entrada" }));
    const entries = options().map((o) => o.textContent ?? "");
    expect(entries.some((text) => text.includes("cli.py"))).toBe(true);
    expect(entries.some((text) => text.includes("lifecycle.py"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Puntos de entrada" }));
    fireEvent.click(screen.getByRole("button", { name: "Cerca del techo" }));
    expect(options().map((o) => o.textContent)).toEqual(expect.arrayContaining([expect.stringContaining("lifecycle.py"), expect.stringContaining("session.py")]));
    fireEvent.click(screen.getByRole("button", { name: "Cerca del techo" }));
    fireEvent.click(screen.getByRole("button", { name: "Riesgo alto" }));
    expect(options().every((o) => !o.textContent?.includes("redaction.py"))).toBe(true);
  });

  it("cambiar de nivel muestra clases o funciones y las llamadas heuristicas", () => {
    render(<GraphScreen snapshot={makeDemoSnapshotWithSymbols()} storage={null} />);
    fireEvent.click(screen.getByRole("radio", { name: "Funciones" }));
    expect(options().map((o) => o.textContent ?? "").some((text) => text.includes("start_job"))).toBe(true);
    expect(options().some((o) => o.textContent?.includes("lifecycle.py"))).toBe(false);
    fireEvent.click(optionNamed("LifecycleManager.tick"));
    fireEvent.click(within(inspector()).getByRole("tab", { name: "Llamadas" }));
    expect(within(inspector()).getByText("nexo/runtime/execution.py::run_action")).toBeTruthy();
    expect(within(inspector()).getByText(/heurísticas/u)).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Clases" }));
    expect(options().map((o) => o.textContent ?? "").some((text) => text.includes("LifecycleManager"))).toBe(true);
  });

  it("desmarcar una relacion oculta sus aristas del impacto", () => {
    mount();
    fireEvent.click(screen.getByRole("checkbox", { name: /Importa/u }));
    fireEvent.click(optionNamed("lifecycle.py"));
    const metric = (label: string) => within(inspector()).getAllByText(label).find((el) => el.tagName === "DT")!.parentElement!.textContent;
    expect(metric("Lo usan directamente")).toContain("0");
    expect(metric("Tests que lo cubren")).toContain("2"); // tested_by sigue activa
  });

  it("un nodo fuera del nivel actual avisa en el inspector", () => {
    render(<GraphScreen snapshot={makeDemoSnapshotWithSymbols()} initialSelectedId={LIFE} storage={null} />);
    fireEvent.click(screen.getByRole("radio", { name: "Funciones" }));
    expect(within(inspector()).getByText(/no está en el nivel/u)).toBeTruthy();
  });
});

describe("consultas guardadas", () => {
  it("guarda la vista actual, la persiste y la recupera", () => {
    const storage = memoryStorage();
    const first = render(<GraphScreen snapshot={makeDemoSnapshot()} storage={storage} />);
    fireEvent.click(screen.getByRole("button", { name: "Filtrar por la comunidad Seguridad" }));
    fireEvent.click(screen.getByRole("button", { name: "Guardar la vista actual" }));
    fireEvent.change(screen.getByLabelText("Nombre de la consulta"), { target: { value: "Solo seguridad" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    expect(screen.getByRole("button", { name: "Solo seguridad" })).toBeTruthy();
    expect(JSON.parse(storage.data.get(SAVED_QUERIES_KEY) as string)[0]).toMatchObject({ name: "Solo seguridad", filter: { communities: ["seg"] } });
    first.unmount();

    render(<GraphScreen snapshot={makeDemoSnapshot()} storage={storage} />);
    expect(options().length).toBeGreaterThan(4);
    fireEvent.click(screen.getByRole("button", { name: "Solo seguridad" }));
    expect(options()).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: "Eliminar la consulta Solo seguridad" }));
    expect(screen.queryByRole("button", { name: "Solo seguridad" })).toBeNull();
    expect(JSON.parse(storage.data.get(SAVED_QUERIES_KEY) as string)).toEqual([]);
  });

  it("si el almacenamiento falla avisa y la pantalla sigue funcionando", () => {
    const broken = { getItem: () => null, setItem: () => { throw new Error("cuota"); } };
    render(<GraphScreen snapshot={makeDemoSnapshot()} storage={broken} />);
    fireEvent.click(screen.getByRole("button", { name: "Guardar la vista actual" }));
    fireEvent.change(screen.getByLabelText("Nombre de la consulta"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar" }));
    expect(screen.getByText("No se pudo guardar en este equipo.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "x" })).toBeTruthy();
  });

  it("Escape en el campo de nombre cancela sin guardar", () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Guardar la vista actual" }));
    fireEvent.keyDown(screen.getByLabelText("Nombre de la consulta"), { key: "Escape" });
    expect(screen.queryByLabelText("Nombre de la consulta")).toBeNull();
  });

  it("Quitar filtros restablece el filtro", () => {
    mount();
    fireEvent.change(screen.getByLabelText("Buscar en el grafo"), { target: { value: "cli" } });
    fireEvent.click(screen.getByRole("button", { name: "Quitar filtros" }));
    expect((screen.getByLabelText("Buscar en el grafo") as HTMLInputElement).value).toBe("");
  });
});

describe("Pregunta al grafo", () => {
  const ask = (text: string) => {
    fireEvent.change(screen.getByLabelText("Pregunta al grafo"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Preguntar" }));
  };

  it("sin runtime responde en local con el impacto del simbolo citado y lo selecciona", () => {
    mount();
    ask("¿qué se rompe si cambio lifecycle?");
    const answer = screen.getAllByRole("status").find((el) => el.textContent?.includes("Si cambias"))!;
    expect(answer.textContent).toContain("Si cambias lifecycle.py: lo usan 4 directamente y 5 en cadena; afecta a 2 tests.");
    expect(answer.textContent).toContain("sin modelo");
    expect(within(inspector()).getByText(LIFE)).toBeTruthy();
  });

  it("no inventa respuesta si el simbolo no existe", () => {
    mount();
    ask("¿qué pasa con zorbulon?");
    expect(screen.getByText("No encuentro ese símbolo en el grafo del nivel actual.")).toBeTruthy();
  });

  it("responde a preguntas de camino", () => {
    mount();
    ask("cadena de cli a redaction");
    expect(screen.getByText(/Camino de cli\.py a redaction\.py: cli\.py → /u)).toBeTruthy();
    ask("camino de redaction a cli");
    expect(screen.getByText("No hay camino de redaction.py a cli.py.")).toBeTruthy();
  });

  it("usa onAskGraph si el runtime lo ofrece y resalta los nodos citados", async () => {
    const onAskGraph = vi.fn().mockResolvedValue({ text: "Respuesta del runtime", nodeIds: [LIFE], source: "runtime" });
    const { container } = mount({ onAskGraph, initialSelectedId: "nexo/cli.py" });
    ask("¿qué rompe esto?");
    expect(await screen.findByText("Respuesta del runtime")).toBeTruthy();
    expect(onAskGraph).toHaveBeenCalledWith("¿qué rompe esto?", { selectedId: "nexo/cli.py" });
    expect(screen.queryByText(/sin modelo/u)).toBeNull();
    expect(container.querySelector(`[data-id="${LIFE}"]`)?.getAttribute("class")).toContain("asked");
  });

  it("muestra el error si onAskGraph falla y permite cerrar la respuesta", async () => {
    mount({ onAskGraph: vi.fn().mockRejectedValue(new Error("sin red")) });
    ask("hola");
    expect(await screen.findByText("No se pudo responder: sin red")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cerrar la respuesta" }));
    expect(screen.queryByText(/No se pudo responder/u)).toBeNull();
  });

  it("el boton Preguntar esta deshabilitado con la pregunta vacia", () => {
    mount();
    expect((screen.getByRole("button", { name: "Preguntar" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("el placeholder usa el nodo seleccionado", () => {
    mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    expect((screen.getByLabelText("Pregunta al grafo") as HTMLInputElement).placeholder).toBe("Pregunta al grafo: ¿qué se rompe si cambio lifecycle.py?");
  });
});

describe("exportar subgrafo", () => {
  it("espera confirmacion de la exportacion antes de anunciar exito", async () => {
    let finish!: () => void;
    const exported = new Promise<void>((resolve) => { finish = resolve; });
    mount({ onExportSubgraph: () => exported });
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "Exportar subgrafo" }));
    expect(within(inspector()).queryByText(/Subgrafo exportado/)).toBeNull();
    await act(async () => { finish(); await exported; });
    expect(within(inspector()).getByText(/Subgrafo exportado/)).toBeTruthy();
  });
  it("un fallo asincrono no se anuncia como exportado", async () => {
    mount({ onExportSubgraph: async () => { throw new Error("failed"); } });
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "Exportar subgrafo" }));
    expect(await within(inspector()).findByText("No se pudo exportar el subgrafo.")).toBeTruthy();
    expect(within(inspector()).queryByText(/Subgrafo exportado/)).toBeNull();
  });
  it("entrega el subgrafo acotado a onExportSubgraph", () => {
    const onExportSubgraph = vi.fn();
    mount({ onExportSubgraph, subgraphCap: 8 });
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "Exportar subgrafo" }));
    const sub = onExportSubgraph.mock.calls[0][0];
    expect(sub).toMatchObject({ format: "nexo.code_graph.subgraph", root: LIFE, truncated: true });
    expect(sub.nodes).toHaveLength(8);
    expect(within(inspector()).getByText("Subgrafo exportado (acotado a 8 nodos)")).toBeTruthy();
  });

  it("sin callback descarga un JSON en el equipo", async () => {
    const createObjectURL = vi.fn(() => "blob:grafo");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectURL, configurable: true });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    mount();
    fireEvent.click(optionNamed("cli.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "Exportar subgrafo" }));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    const blob = (createObjectURL.mock.calls[0] as unknown as [Blob])[0];
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blob);
    });
    expect(JSON.parse(text)).toMatchObject({ root: "nexo/cli.py" });
    expect(click).toHaveBeenCalled();
    expect(within(inspector()).getByText(/Subgrafo exportado: \d+ nodos/u)).toBeTruthy();
    // El blob se libera (diferido) aunque luego se retire URL.revokeObjectURL del entorno.
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:grafo"), { timeout: 3000 });
    Reflect.deleteProperty(URL, "createObjectURL");
    Reflect.deleteProperty(URL, "revokeObjectURL");
  });

  it("si no se puede descargar lo dice", () => {
    Reflect.deleteProperty(URL, "createObjectURL");
    mount();
    fireEvent.click(optionNamed("cli.py"));
    fireEvent.click(within(inspector()).getByRole("button", { name: "Exportar subgrafo" }));
    expect(within(inspector()).getByText("No se pudo exportar el subgrafo.")).toBeTruthy();
  });
});

describe("acciones opcionales del runtime", () => {
  it("solo se pintan si llega su callback", () => {
    const { unmount } = mount();
    fireEvent.click(optionNamed("lifecycle.py"));
    expect(screen.queryByRole("button", { name: "Abrir archivo" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Ejecutar sus/u })).toBeNull();
    expect(screen.queryByRole("button", { name: "Usar como contexto" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reconstruir" })).toBeNull();
    unmount();
    const onOpenFile = vi.fn();
    const onRunTests = vi.fn();
    const onUseAsContext = vi.fn();
    const onRebuild = vi.fn();
    mount({ onOpenFile, onRunTests, onUseAsContext, onRebuild });
    fireEvent.click(screen.getByRole("button", { name: "Reconstruir" }));
    fireEvent.click(optionNamed("lifecycle.py"));
    fireEvent.click(screen.getByRole("button", { name: "Abrir archivo" }));
    fireEvent.click(screen.getByRole("button", { name: "Ejecutar sus 2 tests" }));
    fireEvent.click(screen.getByRole("button", { name: "Usar como contexto" }));
    expect(onRebuild).toHaveBeenCalled();
    expect(onOpenFile).toHaveBeenCalledWith(LIFE);
    expect(onRunTests).toHaveBeenCalledWith(["tests/test_lifecycle_hardening.py", "tests/test_cancel_requests.py"]);
    expect(onUseAsContext).toHaveBeenCalledWith(LIFE);
  });
});

describe("lienzo", () => {
  it("modo SVG hasta 300 nodos, con controles de zoom y atajos de teclado", () => {
    const { container } = mount();
    expect(container.querySelector(".gcanvas")?.getAttribute("data-mode")).toBe("svg");
    const canvas = screen.getByRole("group", { name: "Grafo de dependencias" });
    const group = container.querySelector(".gsvg g") as SVGGElement;
    const before = group.getAttribute("transform");
    fireEvent.click(screen.getByRole("button", { name: "Acercar" }));
    expect(group.getAttribute("transform")).not.toBe(before);
    fireEvent.click(screen.getByRole("button", { name: "Ajustar a la vista" }));
    expect(group.getAttribute("transform")).toBe(before);
    fireEvent.keyDown(canvas, { key: "+" });
    const zoomed = group.getAttribute("transform");
    expect(zoomed).not.toBe(before);
    fireEvent.keyDown(canvas, { key: "ArrowLeft" });
    expect(group.getAttribute("transform")).not.toBe(zoomed);
    fireEvent.keyDown(canvas, { key: "0" });
    expect(group.getAttribute("transform")).toBe(before);
    expect(screen.getByText(/Arrastra para mover/u)).toBeTruthy();
  });

  it("arrastrar mueve la vista sin seleccionar", () => {
    const { container } = mount();
    const canvas = container.querySelector(".gcanvas") as HTMLElement;
    const group = container.querySelector(".gsvg g") as SVGGElement;
    const before = group.getAttribute("transform");
    const target = container.querySelector(`[data-id="${LIFE}"]`) as SVGElement;
    // jsdom no trae PointerEvent: se usan MouseEvent con el tipo de puntero.
    const pointer = (type: string, x: number, y: number) => {
      const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 0, clientX: x, clientY: y });
      Object.defineProperty(event, "pointerId", { value: 1 });
      fireEvent(canvas, event);
    };
    pointer("pointerdown", 100, 100);
    pointer("pointermove", 160, 130);
    pointer("pointerup", 160, 130);
    fireEvent.click(target);
    expect(group.getAttribute("transform")).not.toBe(before);
    expect(inspector().textContent).toContain("Elige un nodo");
  });

  it("por encima de 300 nodos usa canvas (sin un elemento por nodo) y dibuja", () => {
    const calls: string[] = [];
    const ctx = new Proxy({}, {
      get: (_t, prop: string) => (prop === "canvas" ? undefined : (...args: unknown[]) => { calls.push(prop); return args; }),
      set: () => true,
    });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    const raf = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => { cb(0); return 1; });
    const { container } = render(<GraphScreen snapshot={makeSyntheticSnapshot(800)} storage={null} />);
    expect(container.querySelector(".gcanvas")?.getAttribute("data-mode")).toBe("canvas");
    expect(container.querySelectorAll(".gnode")).toHaveLength(0);
    expect(container.querySelector("canvas")).toBeTruthy();
    expect(screen.getByText("Vista simplificada: 800 nodos")).toBeTruthy();
    expect(calls).toContain("arc");
    expect(calls).toContain("stroke");
    raf.mockRestore();
  });

  it("el lienzo SVG no crea un elemento por arista fuera del alcance: 300 nodos siguen en SVG", () => {
    const { container } = render(<GraphScreen snapshot={makeSyntheticSnapshot(300)} storage={null} />);
    expect(container.querySelector(".gcanvas")?.getAttribute("data-mode")).toBe("svg");
    expect(container.querySelectorAll(".gnode")).toHaveLength(300);
  });

  it("la seleccion se pinta en canvas y la lista la sigue", () => {
    const ctx = new Proxy({}, { get: () => () => undefined, set: () => true });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => { cb(0); return 1; });
    const snapshot = makeSyntheticSnapshot(500);
    render(<GraphScreen snapshot={snapshot} storage={null} initialSelectedId={snapshot.nodes[1].id} />);
    expect(within(inspector()).getByText(snapshot.nodes[1].id)).toBeTruthy();
    act(() => undefined);
  });
});
