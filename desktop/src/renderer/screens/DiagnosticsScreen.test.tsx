import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { i18n, setLanguage } from "../i18n";
import { diagnostics } from "../i18n/resources/diagnostics";
import type { NexoBridgeApi } from "../bridge";
import type { BridgeEvent } from "../../shared/protocol";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { DiagnosticsScreen } from "./DiagnosticsScreen";
import { countLogs, logKind, splitKeys, summarizeCredentials, workingDirectories } from "./diagnosticsModel";

const drive = (event: BridgeEvent) => useNexoStore.getState().applyEvent(event);

function reset(): void {
  useNexoStore.setState({
    sidecarState: "ready", sidecarReason: null, protocolOk: null, protocolReported: null, capabilities: null,
    activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {},
    statusSnapshot: null, conversationScope: null, workspace: null, logs: [], activities: [], credentials: [],
    parallelism: 1, messages: [], models: [], commands: [], toasts: [],
  });
}

function seedConversation(): void {
  drive({
    type: "conversation.catalog",
    active_conversation_id: "a",
    conversations: [{
      conversation_id: "a", title: "A", project_id: null, primary_working_directory: null, permission_mode: "ask",
      reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
      created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null,
    }],
  });
}

function installBridge(partial: Partial<NexoBridgeApi>): void {
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = partial;
}

beforeEach(() => {
  i18n.addResourceBundle("es", "diagnostics", diagnostics.es, true, true);
  i18n.addResourceBundle("en", "diagnostics", diagnostics.en, true, true);
  setLanguage("es");
  reset();
});
afterEach(() => {
  cleanup();
  delete (window as unknown as { nexo?: NexoBridgeApi }).nexo;
  Reflect.deleteProperty(navigator, "clipboard");
  setLanguage("es");
});

describe("modelo puro", () => {
  it("separa filas, listas y claves desconocidas sin inventar campos", () => {
    const view = splitKeys({ active_status: "running", active_job_id: "", queued_count: 0, files_read: ["a.py"], files_modified: [], raro: { x: 1 } },
      ["active_job_id", "active_status", "queued_count"], ["files_read", "files_modified"]);
    expect(view.rows.map((row) => row.key)).toEqual(["active_status", "queued_count"]);
    expect(view.lists).toEqual([{ key: "files_read", items: ["a.py"] }]);
    expect(view.unknown).toEqual([{ key: "raro", value: { x: 1 } }]);
    expect(splitKeys(null, ["a"], []).rows).toEqual([]);
  });

  it("clasifica logs, carpetas y credenciales", () => {
    expect(["ERROR", "warning", "info", "debug", "critical"].map(logKind)).toEqual(["error", "warn", "info", "info", "error"]);
    expect(countLogs([{ level: "warn" }, { level: "error" }, { level: "info" }, { level: "WARNING" }])).toEqual({ warnings: 2, errors: 1 });
    expect(workingDirectories({ working_directories: [{ path: "C:/a", role: "primary", available: true }, { nada: 1 }, { path: "C:/b" }] }))
      .toEqual([{ path: "C:/a", role: "primary", available: true }, { path: "C:/b", role: "", available: false }]);
    expect(summarizeCredentials([
      { source: "store", storage: "dpapi" }, { source: "store", storage: "dpapi" }, { source: "environment", storage: "environment" }, { source: "missing", storage: "" },
    ])).toEqual({ total: 4, environment: 1, missing: 1, stored: { dpapi: 2 } });
  });
});

describe("DiagnosticsScreen", () => {
  it("sin datos: estados honestos y nada inventado", () => {
    render(<DiagnosticsScreen />);
    expect(screen.getByRole("heading", { level: 1, name: "Diagnóstico y sistema" })).toBeTruthy();
    expect(screen.getByText("El motor todavía no ha enviado su saludo (handshake).")).toBeTruthy();
    expect(screen.getByText(/El runtime todavía no ha enviado su estado/)).toBeTruthy();
    expect(screen.getByText("Sin eventos recientes.")).toBeTruthy();
    expect(screen.getByText("Sin actividad reciente.")).toBeTruthy();
    expect(screen.getByText("No hay credenciales configuradas.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Actualizar estado" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("declara no disponible todo lo que el bridge no expone", () => {
    render(<DiagnosticsScreen />);
    const section = screen.getByRole("region", { name: "Todavía no disponible" });
    expect(within(section).getAllByText("No disponible todavía")).toHaveLength(6);
    for (const title of ["Comprobaciones del entorno (doctor)", "Product-check y demo", "Aislamiento de ejecución", "API local y Console", "Licencia", "Actualizaciones"]) {
      expect(within(section).getByText(title)).toBeTruthy();
    }
  });

  it("muestra motor, protocolo y capacidades reales con etiquetas legibles", () => {
    drive({
      type: "ready", contract: "x", protocol: "0.5.0",
      capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: ["chat", "status"], events: ["token", "log", "status"] }, features: { mission: 1, approvals: 1 }, extra_capability: 7 } as never,
    });
    useNexoStore.setState({ protocolOk: true, parallelism: 3 });
    render(<DiagnosticsScreen />);
    const engine = screen.getByRole("region", { name: "Motor y protocolo" });
    expect(within(engine).getByText("Listo")).toBeTruthy();
    expect(within(engine).getByText("Compatible")).toBeTruthy();
    expect(within(engine).getByText("0.5.0")).toBeTruthy();
    expect(within(engine).getByText("Procesamiento cancelable en segundo plano")).toBeTruthy();
    expect(within(engine).getByText("Red del puente (bridge)")).toBeTruthy();
    expect(within(engine).getByText("Tipos de petición admitidos").nextElementSibling!.textContent).toBe("2");
    expect(within(engine).getByText("Tipos de evento emitidos").nextElementSibling!.textContent).toBe("3");
    expect(within(engine).getByText("Funciones opcionales del motor").nextElementSibling!.textContent).toBe("approvals v1, mission v1");
    expect(within(engine).getByText("Conversaciones en paralelo").nextElementSibling!.textContent).toBe("3");
    // La capacidad desconocida solo aparece plegada, en Detalles tecnicos.
    expect(within(engine).queryByText("extra_capability")).toBeNull();
    const technical = screen.getByText("Detalles técnicos").closest("details")!;
    expect(technical.open).toBe(false);
    expect(within(technical).getByText("extra_capability")).toBeTruthy();
  });

  it("tolera el handshake plano anterior (sin core ni features)", () => {
    drive({
      type: "ready", contract: "x", protocol: "0.5.0",
      capabilities: { streaming: true, network: false, processing: "threaded_cancelable", requests: ["chat"], events: ["token", "log"] } as never,
    });
    render(<DiagnosticsScreen />);
    const engine = screen.getByRole("region", { name: "Motor y protocolo" });
    expect(within(engine).getByText("Tipos de petición admitidos").nextElementSibling!.textContent).toBe("1");
    expect(within(engine).getByText("Tipos de evento emitidos").nextElementSibling!.textContent).toBe("2");
    expect(within(engine).queryByText("Funciones opcionales del motor")).toBeNull();
  });

  it("si el motor cae muestra la causa real", () => {
    useNexoStore.setState({ sidecarState: "down", sidecarReason: "El sidecar terminó con código 3", protocolOk: false, protocolReported: "9.9" });
    render(<DiagnosticsScreen />);
    const engine = screen.getByRole("region", { name: "Motor y protocolo" });
    expect(within(engine).getByText("Detenido")).toBeTruthy();
    expect(within(engine).getByText("El sidecar terminó con código 3")).toBeTruthy();
    expect(within(engine).getByText("Incompatible")).toBeTruthy();
    expect(within(engine).getByText("9.9")).toBeTruthy();
  });

  it("etiqueta el snapshot de status, plega listas y manda las claves desconocidas a Detalles tecnicos (#0008)", () => {
    seedConversation();
    drive({
      type: "status", conversation_id: "a",
      snapshot: {
        active_job_id: "job-1", active_objective: "Arreglar el bug", active_status: "running", progress_percent: 40,
        confidence: 0.85, can_continue: true, pending_approvals_count: 2, queued_count: 0, last_error: "",
        files_read: ["a.py", "b.py"], files_modified: [], clave_interna_nueva: "valor-x",
      },
    });
    render(<DiagnosticsScreen />);
    const mission = screen.getByRole("region", { name: "Estado de la misión" });
    expect(within(mission).getByText("Trabajo activo")).toBeTruthy();
    expect(within(mission).getByText("Arreglar el bug")).toBeTruthy();
    expect(within(mission).getByText("Progreso").nextElementSibling!.textContent).toBe("40 %");
    expect(within(mission).getByText("Confianza").nextElementSibling!.textContent).toBe("85 %");
    expect(within(mission).getByText("Puede continuar").nextElementSibling!.textContent).toBe("Sí");
    expect(within(mission).getByText("Aprobaciones pendientes").nextElementSibling!.textContent).toBe("2");
    expect(within(mission).getByText("Trabajos en cola").nextElementSibling!.textContent).toBe("0");
    expect(within(mission).queryByText("Último error")).toBeNull();
    expect(within(mission).getByText("2 elementos")).toBeTruthy();
    expect(within(mission).queryByText("Archivos modificados")).toBeNull();
    // Ninguna clave interna cruda en el cuerpo principal.
    for (const raw of ["active_job_id", "progress_percent", "can_continue", "files_read"]) expect(within(mission).queryByText(raw)).toBeNull();

    const technical = screen.getByText("Detalles técnicos").closest("details")!;
    expect(within(technical).getByText("clave_interna_nueva")).toBeTruthy();
    expect(within(technical).getByText("valor-x")).toBeTruthy();
  });

  it("explica un trabajo bloqueado por una accion ambigua y recomienda reanudar por la API local", () => {
    seedConversation();
    drive({ type: "status", conversation_id: "a", snapshot: { active_job_id: "job-1", active_status: "blocked", blocked_reason: "action_effect_ambiguous: write_file a1" } });
    render(<DiagnosticsScreen />);
    const mission = screen.getByRole("region", { name: "Estado de la misión" });
    expect(within(mission).getByText("action_effect_ambiguous: write_file a1")).toBeTruthy();
    expect(within(mission).getByText(/No se sabe si/u)).toBeTruthy();
    expect(within(mission).getByText(/POST \/missions\/<id>\/resume/u)).toBeTruthy();
  });

  it("alcance de la conversacion: modo traducido, carpetas con disponibilidad y claves tecnicas plegadas", () => {
    seedConversation();
    useNexoStore.setState({ workspace: "C:/proyectos/nexo" });
    drive({
      type: "conversation.scope", conversation_id: "a",
      scope: {
        schema: "nexo.scope", schema_version: 2, title: "Mi conversación", permission_mode: "accept_edits",
        primary_working_directory: "C:/proyectos/nexo", additional_working_directories: ["D:/otra"],
        working_directories: [{ path: "C:/proyectos/nexo", role: "primary", available: true }, { path: "D:/otra", role: "extra", available: false }],
      },
    });
    render(<DiagnosticsScreen />);
    const scope = screen.getByRole("region", { name: "Conversación y carpetas" });
    expect(within(scope).getByText("Aceptar ediciones")).toBeTruthy();
    expect(within(scope).getByText("Mi conversación")).toBeTruthy();
    expect(within(scope).getByText("Disponible")).toBeTruthy();
    expect(within(scope).getByText("No disponible")).toBeTruthy();
    expect(within(scope).getByText("Carpetas autorizadas")).toBeTruthy();
    expect(within(scope).getByText("Principal")).toBeTruthy();
    expect(within(scope).queryByText("primary")).toBeNull();
    expect(within(scope).queryByText("schema_version")).toBeNull();
    const technical = screen.getByText("Detalles técnicos").closest("details")!;
    expect(within(technical).getByText("schema_version")).toBeTruthy();
    expect(within(technical).queryByText("working_directories")).toBeNull();
  });

  it("registro: cuenta avisos y errores, filtra y se puede recorrer con teclado", () => {
    drive({ type: "log", level: "info", message: "arranque" });
    drive({ type: "log", level: "warn", message: "lento" });
    drive({ type: "log", level: "error", message: "fallo grave" });
    render(<DiagnosticsScreen />);
    const kpis = document.querySelector(".dg-kpis")!;
    expect(within(kpis as HTMLElement).getByText("Avisos en el registro").nextElementSibling!.textContent).toBe("1");
    expect(within(kpis as HTMLElement).getByText("Errores en el registro").nextElementSibling!.textContent).toBe("1");

    const list = screen.getByRole("list", { name: "Registro del motor" });
    expect(list.tabIndex).toBe(0);
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(within(list).getByText("Aviso")).toBeTruthy();
    expect(within(list).queryByText("warn")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "Avisos y errores" }));
    const filtered = screen.getByRole("list", { name: "Registro del motor" });
    expect(within(filtered).getAllByRole("listitem")).toHaveLength(2);
    expect(within(filtered).queryByText("arranque")).toBeNull();
  });

  it("actividad: tipo visible y datos plegados", () => {
    seedConversation();
    drive({ type: "activity", conversation_id: "a", kind: "git.status", payload: { rama: "main" } });
    render(<DiagnosticsScreen />);
    const item = screen.getByText("git.status").closest("li")!;
    const details = within(item).getByText("Ver datos").closest("details")!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("rama");
  });

  it("credenciales: solo estado, nunca valores", () => {
    useNexoStore.setState({
      credentials: [
        { name: "OPENAI_API_KEY", hint: "", storage: "dpapi", source: "store", updated_at: "x", profiles: [] },
        { name: "OTRA", hint: "", storage: "environment", source: "environment", updated_at: "x", profiles: [] },
      ],
    });
    render(<DiagnosticsScreen />);
    const section = screen.getByRole("region", { name: "Credenciales" });
    expect(within(section).getByText("1 en el almacén seguro (Windows DPAPI)")).toBeTruthy();
    expect(within(section).getByText("1 por variable de entorno")).toBeTruthy();
  });

  it("al montar y al pulsar Actualizar pide status, conversacion y credenciales", () => {
    const requestStatus = vi.fn();
    const requestConversation = vi.fn();
    const listCredentials = vi.fn();
    installBridge({ requestStatus, requestConversation, listCredentials });
    seedConversation();
    render(<DiagnosticsScreen />);
    expect(requestStatus).toHaveBeenCalledWith("a");
    requestStatus.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Actualizar estado" }));
    expect(requestStatus).toHaveBeenCalledWith("a");
    expect(requestConversation).toHaveBeenCalledWith("a");
    expect(listCredentials).toHaveBeenCalled();
  });

  it("Copiar informe vuelca lo mostrado al portapapeles y avisa", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    seedConversation();
    drive({ type: "status", conversation_id: "a", snapshot: { active_objective: "Arreglar el bug", progress_percent: 10 } });
    drive({ type: "log", level: "error", message: "fallo grave" });
    render(<DiagnosticsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Copiar informe" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Informe copiado al portapapeles."));
    const report = String(writeText.mock.calls[0]?.[0]);
    expect(report).toContain("Informe de diagnóstico de Nexo");
    expect(report).toContain("Objetivo: Arreglar el bug");
    expect(report).toContain("Progreso: 10 %");
    expect(report).toContain("[error] fallo grave");
    expect(report).not.toContain("active_objective");
  });

  it("si el portapapeles falla avisa sin romper", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error("no")) } });
    render(<DiagnosticsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Copiar informe" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("No se pudo copiar el informe."));
  });

  it.each([
    ["license", "dg-license", ["dg-license", "dg-updates", "dg-channel"]],
    ["updates", "dg-updates", ["dg-license", "dg-updates", "dg-channel"]],
    ["updates", "dg-channel", ["dg-license", "dg-channel"]],
  ] as const)("al llegar desde Ajustes (%s) baja hasta %s y suelta el foco", (focus, target, present) => {
    const scrolled: string[] = [];
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) { scrolled.push(this.id); };
    useUiStore.setState({ diagnosticsFocus: focus });
    try {
      render(<DiagnosticsScreen maintenance={<>{present.map((id) => <div key={id} id={id}>{id}</div>)}</>} />);
      expect(scrolled).toEqual([target]);
      expect(useUiStore.getState().diagnosticsFocus).toBeNull();
    } finally {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
      useUiStore.setState({ diagnosticsFocus: null });
    }
  });

  it("sin foco no se mueve la vista", () => {
    const scrolled: string[] = [];
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) { scrolled.push(this.id); };
    try {
      render(<DiagnosticsScreen maintenance={<div id="dg-channel">canal</div>} />);
      expect(scrolled).toEqual([]);
    } finally {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    }
  });

  it("textos en ingles", () => {
    setLanguage("en");
    render(<DiagnosticsScreen />);
    expect(screen.getByRole("heading", { level: 1, name: "Diagnostics and system" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy report" })).toBeTruthy();
  });
});

describe("recursos i18n de diagnostics", () => {
  const keys = (value: unknown, prefix = ""): string[] =>
    value && typeof value === "object"
      ? Object.entries(value).flatMap(([key, child]) => keys(child, prefix ? `${prefix}.${key}` : key)).sort()
      : [prefix];

  it("es y en tienen las mismas claves", () => {
    expect(keys(diagnostics.en)).toEqual(keys(diagnostics.es));
  });
});
