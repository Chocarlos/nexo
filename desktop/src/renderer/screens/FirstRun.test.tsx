import { dismissScopeChange, useScopeChange } from "../scopeChange";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { FirstRun, shouldShowFirstRun } from "./FirstRun";
import { installBridge, model, registerModelsText, removeBridge, resetStore, seedConversation } from "./testing";

beforeAll(registerModelsText);
beforeEach(resetStore);
afterEach(() => {
  cleanup();
  removeBridge();
  setLanguage("es");
});

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const heading = () => document.activeElement as HTMLElement;

function renderAtStep(step: "engine" | "model" | "cloud" | "project", handlers: { onFinish?: () => void; onOpenModels?: () => void } = {}) {
  const view = render(<FirstRun onFinish={handlers.onFinish ?? vi.fn()} onOpenModels={handlers.onOpenModels ?? vi.fn()} />);
  click("Empezar");
  const order = ["engine", "model", "cloud", "project"] as const;
  for (let index = 0; index < order.indexOf(step); index += 1) click("Continuar");
  return view;
}

describe("shouldShowFirstRun", () => {
  const base = { sidecarState: "ready", conversationOrder: [], catalogHydrated: true, dismissed: false } as const;

  it("se muestra con motor listo, catalogo hidratado, sin conversaciones y sin descarte", () => {
    expect(shouldShowFirstRun(base)).toBe(true);
  });

  it("no se muestra sin hidratar el catalogo (catalogo aun sin cargar)", () => {
    expect(shouldShowFirstRun({ ...base, catalogHydrated: false })).toBe(false);
  });

  it("instalacion nueva real: una sola conversacion (desktop-default) con historial cargado y vacio", () => {
    const fresh = { historyHydrated: true, messages: [] };
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["desktop-default"], conversationsById: { "desktop-default": fresh } })).toBe(true);
    // Historial aun sin cargar: no se muestra (sin parpadeo a quien ya tiene mensajes).
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["desktop-default"], conversationsById: { "desktop-default": { historyHydrated: false, messages: [] } } })).toBe(false);
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["desktop-default"] })).toBe(false);
    // Con mensajes, o con mas de una conversacion, no es un primer arranque.
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["desktop-default"], conversationsById: { "desktop-default": { historyHydrated: true, messages: [{}] } } })).toBe(false);
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["a", "b"], conversationsById: { a: fresh, b: fresh } })).toBe(false);
  });

  it("no se muestra si hay conversaciones, el motor no esta listo o ya se descarto", () => {
    expect(shouldShowFirstRun({ ...base, conversationOrder: ["a"] })).toBe(false);
    expect(shouldShowFirstRun({ ...base, dismissed: true })).toBe(false);
    for (const sidecarState of ["starting", "reconnecting", "down"] as const) {
      expect(shouldShowFirstRun({ ...base, sidecarState })).toBe(false);
    }
  });

  it("sigue la senal real del store: catalogo vacio hidratado si, conversaciones no", () => {
    const view = (dismissed = false) => shouldShowFirstRun({ ...useNexoStore.getState(), dismissed });
    expect(view()).toBe(false);
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [], active_conversation_id: null });
    expect(view()).toBe(true);
    expect(view(true)).toBe(false);
    // Como en una instalacion nueva real: una conversacion con historial vacio sigue siendo primer arranque.
    seedConversation([model({ target_id: "x" })]);
    expect(view()).toBe(true);
    useNexoStore.getState().applyEvent({ type: "conversation.history", conversation_id: "a", messages: [{ role: "user", content: "hola" }] });
    expect(view()).toBe(false);
  });
});

describe("bienvenida", () => {
  it("muestra la marca con el motivo de dos nodos y permite saltar o empezar", () => {
    const onFinish = vi.fn();
    const { container } = render(<FirstRun onFinish={onFinish} onOpenModels={vi.fn()} />);
    expect(screen.getByRole("region", { name: "Asistente de primer arranque" })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "Bienvenido a Nexo" })).toBeTruthy();
    expect(container.querySelector("svg.nl circle.n2")).not.toBeNull();
    const brand = container.querySelector(".fr-hero__marks img");
    expect(brand?.getAttribute("width")).toBe("56");
    click("Saltar el asistente");
    expect(onFinish).toHaveBeenCalledTimes(1);
  });
});

describe("paso 1: motor", () => {
  it("con motor y protocolo correctos muestra el estado real y deja continuar; el foco va al titulo", () => {
    renderAtStep("engine");
    expect(heading().textContent).toBe("Estado del motor");
    expect(screen.getByText("Listo")).toBeTruthy();
    expect(screen.getByText("Compatible")).toBeTruthy();
    expect(screen.getByText("Paso 1 de 4")).toBeTruthy();
    const steps = screen.getByRole("list", { name: "Pasos del asistente" });
    expect(steps.querySelector("[aria-current=step]")!.textContent).toContain("Motor");
    expect((screen.getByRole("button", { name: "Continuar" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("si el motor cae muestra la causa real y bloquea continuar, pero no saltar", () => {
    const onFinish = vi.fn();
    useNexoStore.setState({ sidecarState: "down", sidecarReason: "El sidecar terminó con código 3" });
    renderAtStep("engine", { onFinish });
    expect(screen.getByText("Detenido")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Causa: El sidecar terminó con código 3");
    expect((screen.getByRole("button", { name: "Continuar" }) as HTMLButtonElement).disabled).toBe(true);
    click("Saltar el asistente");
    expect(onFinish).toHaveBeenCalledTimes(1);
  });

  it("con protocolo incompatible muestra la version informada y bloquea", () => {
    useNexoStore.setState({ protocolOk: false, protocolReported: "9.9" });
    renderAtStep("engine");
    expect(screen.getByText("Incompatible (versión informada: 9.9)")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Continuar" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("arrancando: protocolo pendiente y la causa no se inventa", () => {
    useNexoStore.setState({ sidecarState: "starting", protocolOk: null });
    renderAtStep("engine");
    expect(screen.getByText("Iniciando…")).toBeTruthy();
    expect(screen.getByText("Comprobando…")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
    expect((screen.getByRole("button", { name: "Continuar" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("paso 2: modelo", () => {
  it("sin conversacion explica por que no hay modelos y permite crear una", () => {
    const createConversation = vi.fn();
    installBridge({ createConversation, listCredentials: vi.fn() });
    renderAtStep("model");
    expect(heading().textContent).toBe("Elige un modelo");
    expect(screen.getByText(/El runtime informa de los modelos por conversación/)).toBeTruthy();
    click("Crear una conversación");
    expect(createConversation).toHaveBeenCalledTimes(1);
  });

  it("elige entre los modelos listos (radio) y llama a setModel; los bloqueados no aparecen", () => {
    const setModel = vi.fn();
    installBridge({ setModel, listCredentials: vi.fn() });
    seedConversation([
      model({ target_id: "qwen", display_name: "Qwen local" }),
      model({ target_id: "gpt", display_name: "GPT nube", provider: "openai_compatible", scope: "cloud" }),
      model({ target_id: "llama", display_name: "Llama bloqueado", ready: false, blocker: "Falta descargar" }),
    ], "qwen");
    renderAtStep("model");
    const group = screen.getByRole("radiogroup", { name: "Modelos listos" });
    expect(group).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(2);
    expect(screen.queryByText("Llama bloqueado")).toBeNull();
    expect((screen.getByRole("radio", { name: /Qwen local/ }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText("Modelo elegido: Qwen local")).toBeTruthy();

    fireEvent.click(screen.getByRole("radio", { name: /GPT nube/ }));
    expect(setModel).toHaveBeenCalledWith("a", "gpt");
    // La eleccion no es efectiva hasta que el bridge la confirma con model.changed.
    expect(screen.getByText("Modelo elegido: Qwen local")).toBeTruthy();
    act(() => {
      useNexoStore.getState().applyEvent({ type: "model.changed", conversation_id: "a", model: model({ target_id: "gpt", display_name: "GPT nube", provider: "openai_compatible", scope: "cloud" }) });
    });
    expect(screen.getByText("Modelo elegido: GPT nube")).toBeTruthy();
  });

  it("sin ningun modelo listo muestra los blocker reales y ofrece abrir Modelos", () => {
    const onOpenModels = vi.fn();
    seedConversation([
      model({ target_id: "llama", display_name: "Llama 3", ready: false, blocker: "Ollama no responde" }),
      model({ target_id: "cpp", display_name: "Qwen cpp", provider: "llamacpp", ready: false }),
    ]);
    installBridge({ listCredentials: vi.fn() });
    renderAtStep("model", { onOpenModels });
    expect(screen.getByText("Ningún modelo está listo todavía. Estos son los motivos:")).toBeTruthy();
    expect(screen.getByText("Ollama no responde")).toBeTruthy();
    expect(screen.getByText("Sin detalle del motivo")).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
    click("Abrir Modelos y proveedores");
    expect(onOpenModels).toHaveBeenCalledTimes(1);
  });
});

describe("paso 3: nube (opcional)", () => {
  it("permite guardar una credencial y omitir el paso", () => {
    const setCredential = vi.fn();
    installBridge({ setCredential, listCredentials: vi.fn() });
    seedConversation([model({ target_id: "qwen" })]);
    renderAtStep("cloud");
    expect(heading().textContent).toBe("Conectar la nube (opcional)");
    expect(screen.getByText("Paso 3 de 4")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "sk-secreto" } });
    fireEvent.submit(screen.getByRole("button", { name: "Guardar de forma segura" }).closest("form")!);
    expect(setCredential).toHaveBeenCalledWith("a", "OPENAI_API_KEY", "sk-secreto");
    expect((screen.getByLabelText("API key") as HTMLInputElement).value).toBe("");
    expect(document.body.textContent).not.toContain("sk-secreto");

    click("Omitir este paso");
    expect(heading().textContent).toBe("Abre una carpeta como proyecto");
  });

  it("lista las credenciales ya guardadas y se puede continuar sin ninguna", () => {
    installBridge({ listCredentials: vi.fn() });
    useNexoStore.setState({
      credentials: [{ name: "OPENAI_API_KEY", hint: "", storage: "keyring", source: "store", updated_at: "x", profiles: [] }],
    });
    seedConversation([model({ target_id: "qwen" })]);
    renderAtStep("cloud");
    expect(screen.getByText("Credenciales guardadas: OPENAI_API_KEY")).toBeTruthy();
    click("Continuar");
    expect(heading().textContent).toBe("Abre una carpeta como proyecto");
  });
});

describe("paso 4: proyecto", () => {
  it("con conversacion abre la carpeta como proyecto y Terminar avisa", async () => {
    const pickDirectory = vi.fn(async () => "C:/proyectos/nexo");
    const openAsProject = vi.fn();
    const onFinish = vi.fn();
    installBridge({ pickDirectory, openAsProject, listCredentials: vi.fn() });
    seedConversation([model({ target_id: "qwen" })]);
    renderAtStep("project", { onFinish });
    expect(screen.getByText("Todavía no has elegido ninguna carpeta.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Continuar" })).toBeNull();

    click("Elegir carpeta…");
    await waitFor(() => expect(useScopeChange.getState().change).toMatchObject({ conversationId: "a", path: "C:/proyectos/nexo", tool: "open_as_project", phase: "confirm" }));
    expect(openAsProject).not.toHaveBeenCalled();
    dismissScopeChange();
    click("Terminar");
    expect(onFinish).toHaveBeenCalledTimes(1);
  });

  it("sin conversacion elige el workspace y lo muestra", async () => {
    const pickWorkspace = vi.fn(async () => "C:/proyectos/otro");
    installBridge({ pickWorkspace, listCredentials: vi.fn() });
    seedConversation([model({ target_id: "qwen" })]);
    renderAtStep("project");
    // La conversación puede desaparecer tras validar Modelo; elegir workspace sigue disponible.
    act(() => useNexoStore.setState({ activeConversationId: null, models: [] }));
    click("Elegir carpeta…");
    await waitFor(() => expect(screen.getByText("Carpeta autorizada: C:/proyectos/otro")).toBeTruthy());
  });
});

describe("navegacion y teclado", () => {
  it("Atras vuelve paso a paso hasta la bienvenida y el foco sigue el titulo", () => {
    installBridge({ listCredentials: vi.fn() });
    renderAtStep("model");
    click("Atrás");
    expect(heading().textContent).toBe("Estado del motor");
    click("Atrás");
    expect(screen.getByRole("heading", { level: 1, name: "Bienvenido a Nexo" })).toBeTruthy();
  });

  it("todo el asistente se maneja con teclado: el boton enfocado se activa con Enter", async () => {
    render(<FirstRun onFinish={vi.fn()} onOpenModels={vi.fn()} />);
    const start = screen.getByRole("button", { name: "Empezar" });
    // autoFocus de react-aria espera a la transicion cuando la modalidad es virtual.
    await waitFor(() => expect(document.activeElement).toBe(start));
    fireEvent.keyDown(start, { key: "Enter" });
    fireEvent.keyUp(start, { key: "Enter" });
    expect(heading().textContent).toBe("Estado del motor");
  });

  it("textos en ingles", () => {
    setLanguage("en");
    render(<FirstRun onFinish={vi.fn()} onOpenModels={vi.fn()} />);
    expect(screen.getByRole("heading", { level: 1, name: "Welcome to Nexo" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Get started" })).toBeTruthy();
  });
});
