import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { MODEL_BLOCKER_CLOUD_LICENSE, type CredentialDescriptor } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { ModelsScreen } from "./ModelsScreen";
import { groupModelsByProvider, isValidCredentialName } from "./modelsView";
import { models as modelsText } from "../i18n/resources/models";
import { installBridge, model, registerModelsText, removeBridge, resetStore, seedConversation } from "./testing";

const MODELS = [
  model({ target_id: "qwen", display_name: "Qwen3 Coder", model: "qwen3-coder", capabilities: ["tools", "code"] }),
  model({ target_id: "llama", display_name: "Llama 3", model: "llama3", ready: false }),
  model({ target_id: "cpp", display_name: "Qwen cpp", provider: "llamacpp", model: "q.gguf", ready: false, blocker: "Servidor llama.cpp no detectado" }),
  model({ target_id: "gpt", display_name: "GPT nube", provider: "openai_compatible", model: "gpt-4.1", scope: "cloud", capabilities: ["tools"] }),
];

beforeAll(registerModelsText);
beforeEach(resetStore);
afterEach(() => {
  cleanup();
  removeBridge();
  setLanguage("es");
});

describe("agrupacion por proveedor (pura)", () => {
  it("deriva estado, alcance y bloqueos reales; ignora auto y siempre lista los proveedores conocidos", () => {
    const groups = groupModelsByProvider([...MODELS, model({ target_id: "auto", display_name: "Auto", provider: "nexo" })]);
    expect(groups.map((group) => group.provider)).toEqual(["ollama", "llamacpp", "openai_compatible", "anthropic"]);
    const [ollama, cpp, openai, anthropic] = groups;
    expect(ollama).toMatchObject({ status: "partial", readyCount: 1, scope: "local", blockers: [], blockerUnknown: true });
    expect(cpp).toMatchObject({ status: "blocked", blockers: ["Servidor llama.cpp no detectado"], blockerUnknown: false });
    expect(openai).toMatchObject({ status: "ready", scope: "cloud" });
    expect(anthropic).toMatchObject({ status: "none", scope: "unknown" });
  });

  it("el bloqueo por licencia cloud se agrupa con su codigo estable", () => {
    const locked = model({ target_id: "gpt", provider: "openai_compatible", scope: "cloud", ready: false, blocker: MODEL_BLOCKER_CLOUD_LICENSE });
    const openai = groupModelsByProvider([locked]).find((group) => group.provider === "openai_compatible");
    expect(openai).toMatchObject({ status: "blocked", blockers: [MODEL_BLOCKER_CLOUD_LICENSE], blockerUnknown: false });
  });

  it("anade proveedores desconocidos al final y valida alias de credencial", () => {
    const groups = groupModelsByProvider([model({ target_id: "x", provider: "otro" })]);
    expect(groups.at(-1)?.provider).toBe("otro");
    expect(isValidCredentialName("OPENAI_API_KEY")).toBe(true);
    expect(isValidCredentialName("openai")).toBe(false);
    expect(isValidCredentialName("AB")).toBe(false);
    expect(isValidCredentialName("1ABC")).toBe(false);
  });
});

describe("ModelsScreen sin conversacion", () => {
  it("explica que los modelos se consultan desde una conversacion y permite crear una", () => {
    const createConversation = vi.fn();
    installBridge({ createConversation, listCredentials: vi.fn() });
    render(<ModelsScreen />);
    expect(screen.getByText("Los modelos se consultan desde una conversación")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Modelos disponibles" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Crear una conversación" }));
    expect(createConversation).toHaveBeenCalledTimes(1);
  });

  it("avisa cuando el motor no esta listo", () => {
    useNexoStore.setState({ sidecarState: "down" });
    installBridge({ listCredentials: vi.fn() });
    render(<ModelsScreen />);
    expect(screen.getByRole("status").textContent).toContain("El runtime no está listo");
    expect((screen.getByRole("button", { name: "Crear una conversación" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("ModelsScreen con modelos", () => {
  beforeEach(() => {
    installBridge({ listCredentials: vi.fn(), setModel: vi.fn() });
    seedConversation(MODELS, "qwen");
  });

  it("agrupa proveedores con estado real, bloqueos y sin proveedores inventados", () => {
    render(<ModelsScreen />);
    const card = (name: string) => screen.getByRole("article", { name });
    expect(within(card("Ollama")).getByText("Parcial")).toBeTruthy();
    expect(within(card("Ollama")).getByText("1 de 2 modelos listos")).toBeTruthy();
    expect(within(card("Ollama")).getByText("Bloqueo: Sin detalle del motivo")).toBeTruthy();
    expect(within(card("llama.cpp")).getByText("Con bloqueo")).toBeTruthy();
    expect(within(card("llama.cpp")).getByText("Bloqueo: Servidor llama.cpp no detectado")).toBeTruthy();
    expect(within(card("OpenAI compatible")).getByText("Listo")).toBeTruthy();
    expect(within(card("OpenAI compatible")).getByText("Nube · opcional")).toBeTruthy();
    expect(within(card("Anthropic")).getByText("Sin modelos")).toBeTruthy();
    expect(within(card("Anthropic")).getByText("No hay modelos de este proveedor en la configuración actual.")).toBeTruthy();
  });

  it("lista modelos con capacidades y alcance, y marca el que esta en uso", () => {
    render(<ModelsScreen />);
    const list = screen.getByRole("list", { name: "Modelos disponibles" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    const qwen = rows[0]!;
    expect(within(qwen).getByText("Qwen3 Coder")).toBeTruthy();
    expect(within(qwen).getByText("Local")).toBeTruthy();
    expect(within(qwen).getByText("tools")).toBeTruthy();
    expect(within(qwen).getByText("code")).toBeTruthy();
    expect(within(qwen).getByText("En uso")).toBeTruthy();
    expect(within(qwen).queryByRole("button")).toBeNull();
    expect(within(rows[1]!).getByText("Sin capacidades declaradas")).toBeTruthy();
    expect(within(rows[3]!).getByText("Nube")).toBeTruthy();
  });

  it("Usar en esta conversacion llama a setModel; un modelo bloqueado no se puede usar", () => {
    const setModel = vi.fn();
    installBridge({ listCredentials: vi.fn(), setModel });
    render(<ModelsScreen />);
    const blocked = screen.getByRole("button", { name: "Usar Llama 3 en esta conversación" }) as HTMLButtonElement;
    expect(blocked.disabled).toBe(true);
    fireEvent.click(blocked);
    expect(setModel).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Usar GPT nube en esta conversación" }));
    expect(setModel).toHaveBeenCalledWith("a", "gpt");
    // Sin model.changed la seleccion solo esta pendiente, no en uso (A9).
    expect(useNexoStore.getState().conversationsById.a?.summary.model_target_id).toBe("qwen");
    expect(useNexoStore.getState().conversationsById.a?.pendingModelId).toBe("gpt");
  });

  it("avisa de la confirmacion de envio a la nube (salvo en Automatico) y declara lo que aun no esta disponible sin cifras inventadas", () => {
    const { container } = render(<ModelsScreen />);
    expect(screen.getByText("La nube pide confirmación, salvo en Automático")).toBeTruthy();
    // En Automatico la nube no pide aprobacion (nexo/permission_policy.py): el texto no puede prometer lo contrario.
    expect(screen.getByText(/Con «Automático» el envío a la nube no se confirma/)).toBeTruthy();
    expect(screen.getAllByText("No disponible todavía")).toHaveLength(4);
    expect(screen.getByText("Descarga de modelos")).toBeTruthy();
    expect(screen.getByText("Orden de respaldo entre modelos")).toBeTruthy();
    expect(container.textContent).not.toMatch(/tok\/s|\d+\s?ms\b/);
  });

  it("muestra el boton del asistente solo si se pasa el manejador", () => {
    const onOpenFirstRun = vi.fn();
    const { rerender } = render(<ModelsScreen />);
    expect(screen.queryByRole("button", { name: "Asistente de primer uso" })).toBeNull();
    rerender(<ModelsScreen onOpenFirstRun={onOpenFirstRun} />);
    fireEvent.click(screen.getByRole("button", { name: "Asistente de primer uso" }));
    expect(onOpenFirstRun).toHaveBeenCalledTimes(1);
  });

  it("traduce el bloqueo por licencia cloud en el proveedor y en el modelo (es/en), sin mostrar el codigo", () => {
    seedConversation([model({ target_id: "gpt", display_name: "GPT nube", provider: "openai_compatible", model: "gpt-4.1", scope: "cloud", ready: false, blocker: MODEL_BLOCKER_CLOUD_LICENSE })], "gpt");
    const { container } = render(<ModelsScreen />);
    expect(screen.getAllByText("Bloqueo: Requiere una licencia con perfiles cloud").length).toBeGreaterThan(0);
    expect(container.textContent).not.toContain(MODEL_BLOCKER_CLOUD_LICENSE);
    cleanup();
    setLanguage("en");
    const english = render(<ModelsScreen />);
    expect(screen.getAllByText("Blocker: Requires a license with cloud profiles").length).toBeGreaterThan(0);
    expect(english.container.textContent).not.toContain(MODEL_BLOCKER_CLOUD_LICENSE);
  });

  it("textos en ingles", () => {
    setLanguage("en");
    render(<ModelsScreen />);
    expect(screen.getByRole("heading", { level: 1, name: "Models and providers" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Use GPT nube in this conversation" })).toBeTruthy();
  });
});

describe("credenciales (equivalente al modal anterior)", () => {
  const STORED: CredentialDescriptor = { name: "OPENAI_API_KEY", hint: "", storage: "keyring", source: "store", updated_at: "2026-01-01T00:00:00Z", profiles: ["openai"] };

  beforeEach(() => {
    useNexoStore.setState({ credentials: [STORED], activeConversationId: "a" });
  });

  it("pide el estado de credenciales al montar", () => {
    const listCredentials = vi.fn();
    installBridge({ listCredentials });
    render(<ModelsScreen />);
    expect(listCredentials).toHaveBeenCalledWith("a");
  });

  it("envia la clave una sola vez, la limpia y no la guarda en Zustand", () => {
    const setCredential = vi.fn();
    installBridge({ setCredential, listCredentials: vi.fn() });
    render(<ModelsScreen />);
    const key = "sk-live-123456789";
    const input = screen.getByLabelText("API key") as HTMLInputElement;
    expect(input.type).toBe("password");
    fireEvent.change(input, { target: { value: key } });
    fireEvent.submit(screen.getByRole("button", { name: "Guardar de forma segura" }).closest("form")!);
    expect(setCredential).toHaveBeenCalledWith("a", "OPENAI_API_KEY", key);
    expect((screen.getByLabelText("API key") as HTMLInputElement).value).toBe("");
    expect(JSON.stringify(useNexoStore.getState())).not.toContain(key);
    expect(document.body.textContent).not.toContain(key);
  });

  it("guarda con la primera conversacion del catalogo cuando no hay activa", () => {
    const setCredential = vi.fn();
    installBridge({ setCredential, listCredentials: vi.fn() });
    useNexoStore.setState({ activeConversationId: null, conversationOrder: ["conv-backup-123"] });
    render(<ModelsScreen />);
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "sk-fallback-key" } });
    fireEvent.submit(screen.getByRole("button", { name: "Guardar de forma segura" }).closest("form")!);
    expect(setCredential).toHaveBeenCalledWith("conv-backup-123", "OPENAI_API_KEY", "sk-fallback-key");
  });

  it("valida el nombre (mayusculas forzadas) y exige una clave", () => {
    const setCredential = vi.fn();
    installBridge({ setCredential, listCredentials: vi.fn() });
    render(<ModelsScreen />);
    const alias = screen.getByLabelText("Alias de credencial") as HTMLInputElement;
    const form = screen.getByRole("button", { name: "Guardar de forma segura" }).closest("form")!;

    fireEvent.change(alias, { target: { value: "mi clave" } });
    expect(alias.value).toBe("MI CLAVE");
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "x" } });
    fireEvent.submit(form);
    expect(screen.getByRole("alert").textContent).toBe("Usa el nombre de variable del proveedor, por ejemplo OPENAI_API_KEY.");
    expect(setCredential).not.toHaveBeenCalled();

    fireEvent.change(alias, { target: { value: "ANTHROPIC_API_KEY" } });
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "" } });
    fireEvent.submit(form);
    expect(screen.getByRole("alert").textContent).toBe("Introduce una clave antes de guardarla.");
    expect(setCredential).not.toHaveBeenCalled();
  });

  it("no envia si el sidecar no esta listo y avisa si el runtime rechaza", () => {
    const setCredential = vi.fn();
    installBridge({ setCredential, listCredentials: vi.fn() });
    useNexoStore.setState({ sidecarState: "down" });
    const { unmount } = render(<ModelsScreen />);
    expect((screen.getByRole("button", { name: "Guardar de forma segura" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Actualizar estado" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Eliminar la credencial OPENAI_API_KEY" }) as HTMLButtonElement).disabled).toBe(true);
    unmount();

    // Motor listo pero sin bridge: saveCredential devuelve false y se muestra un aviso sin perder el secreto en pantalla.
    useNexoStore.setState({ sidecarState: "ready" });
    removeBridge();
    render(<ModelsScreen />);
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "sk-x" } });
    fireEvent.submit(screen.getByRole("button", { name: "Guardar de forma segura" }).closest("form")!);
    expect(screen.getByRole("alert").textContent).toBe("El runtime no está listo para guardar credenciales.");
    expect((screen.getByLabelText("API key") as HTMLInputElement).value).toBe("");
    expect(setCredential).not.toHaveBeenCalled();
  });

  it("muestra credentialError del store y lo limpia al escribir", () => {
    installBridge({ listCredentials: vi.fn() });
    useNexoStore.setState({ credentialError: "El backend de almacenamiento no está disponible" });
    render(<ModelsScreen />);
    expect(screen.getByRole("alert").textContent).toContain("El backend de almacenamiento no está disponible");
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "x" } });
    expect(useNexoStore.getState().credentialError).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("etiquetas legibles de almacenamiento, origen y prioridad del entorno", () => {
    installBridge({ listCredentials: vi.fn() });
    useNexoStore.setState({
      credentials: [
        { name: "KEY_1", hint: "", storage: "dpapi", source: "store", updated_at: "x", profiles: [] },
        { name: "KEY_2", hint: "****", storage: "file", source: "store", updated_at: "x", profiles: [] },
        { name: "KEY_3", hint: "", storage: "environment", source: "environment", updated_at: "x", profiles: ["cloud"] },
        { name: "KEY_4", hint: "", storage: "", source: "missing", updated_at: "x", profiles: [] },
      ],
    });
    render(<ModelsScreen />);
    expect(screen.getByText("Windows DPAPI (cifrado)")).toBeTruthy();
    expect(screen.getByText("**** · Archivo local protegido (chmod 600)")).toBeTruthy();
    expect(screen.getByText("Variable de entorno (prioridad)")).toBeTruthy();
    expect(screen.getByText("Perfiles: cloud")).toBeTruthy();
    expect(screen.getByText(/variable de entorno del mismo nombre tiene prioridad/i)).toBeTruthy();
    // Solo las claves del almacen se pueden borrar.
    expect(screen.getAllByRole("button", { name: /^Eliminar la credencial/ })).toHaveLength(2);
  });

  it("borrar pide confirmacion: cancelar no borra, confirmar si", async () => {
    const deleteCredential = vi.fn();
    installBridge({ deleteCredential, listCredentials: vi.fn() });
    render(<ModelsScreen />);

    fireEvent.click(screen.getByRole("button", { name: "Eliminar la credencial OPENAI_API_KEY" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Eliminar credencial" });
    expect(dialog.textContent).toContain("OPENAI_API_KEY");
    expect(deleteCredential).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(deleteCredential).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Eliminar la credencial OPENAI_API_KEY" }));
    const again = await screen.findByRole("alertdialog");
    fireEvent.click(within(again).getByRole("button", { name: "Eliminar" }));
    expect(deleteCredential).toHaveBeenCalledWith("a", "OPENAI_API_KEY");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });
});

describe("recursos i18n", () => {
  const keys = (value: unknown, prefix = ""): string[] =>
    value && typeof value === "object"
      ? Object.entries(value).flatMap(([key, child]) => keys(child, prefix ? `${prefix}.${key}` : key)).sort()
      : [prefix];

  it("es y en tienen exactamente las mismas claves", () => {
    expect(keys(modelsText.en)).toEqual(keys(modelsText.es));
  });
});
