import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { i18n, setLanguage } from "../i18n";
import type { BridgeEvent, ConversationSummary, IsolationView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { PROTOCOL_VERSION } from "../../shared/protocol";
import { normalizeBridgeEvent } from "../../main/ndjson";
import { useNexoStore } from "../store";
import { DEFAULT_PREFS, useUiStore } from "../uiStore";
import { SettingsScreen } from "./SettingsScreen";

const summary: ConversationSummary = {
  conversation_id: "c1", title: "Refactor CLI", project_id: null, primary_working_directory: null, permission_mode: "ask",
  reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", archived_at: null,
};
const source = (path: string) => readFileSync(resolve(process.cwd(), path), "utf8");

describe("Ajustes", () => {
  const originalNavigate = useUiStore.getState().navigate;
  beforeEach(() => {
    useUiStore.setState({ route: "settings", navigate: originalNavigate });
    useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, permissionMode: "ask" });
  });
  afterEach(() => {
    cleanup();
    delete (globalThis as unknown as { nexo?: unknown }).nexo;
  });

  it("mantiene Apariencia funcional", () => {
    render(<SettingsScreen />);
    expect(screen.getByRole("heading", { name: "Apariencia" })).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Oscuro" }));
    expect(useUiStore.getState().prefs.themeMode).toBe("dark");
    fireEvent.click(screen.getByRole("radio", { name: "Compacta" }));
    expect(useUiStore.getState().prefs.density).toBe("compact");
  });

  it("enumera solo atajos que existen en el código", () => {
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Atajos de teclado" }));
    const keys = Array.from(document.querySelectorAll("kbd")).map((element) => element.textContent);
    expect(keys).toEqual(["Ctrl B", "Ctrl N", "Ctrl ,", "Ctrl U", "Enter", "Mayús Enter", "Esc"]);
    // Si alguien quita un manejador, este test obliga a actualizar la lista.
    const shell = source("src/renderer/shell/AppShell.tsx");
    for (const key of ['key === "b"', 'key === "n"', 'key === ","']) expect(shell).toContain(key);
    const composer = source("src/renderer/components/Composer.tsx");
    expect(composer).toContain('event.key.toLowerCase() === "u"');
    expect(composer).toContain('event.key === "Enter" && !event.shiftKey');
    // Esc rechaza en la tarjeta en linea; en el modal de nube lo cubre el Dialog (ApprovalModal.test.tsx).
    expect(source("src/renderer/components/InlineApproval.tsx")).toContain('event.key === "Escape"');
  });

  it("sin conversación activa los modos de permiso no se pueden cambiar", () => {
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Permisos y aprobaciones" }));
    expect(screen.getByText(/no existe un ajuste global/u)).toBeTruthy();
    expect(screen.getByText("Abre una conversación para cambiar su modo de permisos.")).toBeTruthy();
    for (const mode of ["Preguntar antes", "Aceptar ediciones", "Automático"]) {
      expect(screen.getByRole("button", { name: `Usar en esta conversación: ${mode}` }).hasAttribute("disabled")).toBe(true);
    }
  });

  it("los textos de permisos son fieles a permission_policy y el cambio va a la conversación activa", () => {
    const setPermission = vi.fn();
    (globalThis as unknown as { nexo: { setPermission: typeof setPermission } }).nexo = { setPermission };
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary], active_conversation_id: null });
    useNexoStore.setState({ activeConversationId: "c1", permissionMode: "ask" });
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Permisos y aprobaciones" }));
    expect(screen.getByText("Conversación activa: Refactor CLI")).toBeTruthy();
    expect(screen.getByText(/Omite las aprobaciones ordinarias, incluido el envío a la nube cuando la política lo permite/u)).toBeTruthy();
    expect(screen.getByText(/Comandos y envíos a la nube siguen pidiendo aprobación/u)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Actual: Preguntar antes" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Usar en esta conversación: Aceptar ediciones" }));
    expect(setPermission).toHaveBeenCalledWith("c1", "accept_edits");
  });

  it("usa el permiso web de la conversación recibido del sidecar y envía el comando local", () => {
    const sendChat = vi.fn();
    (globalThis as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { sendChat };
    const { applyEvent } = useNexoStore.getState();
    useNexoStore.setState({ sidecarState: "ready" });
    applyEvent({ type: "conversation.catalog", conversations: [summary], active_conversation_id: "c1" });
    useNexoStore.setState({ activeConversationId: "c1" });
    const scope = normalizeBridgeEvent({
      type: "conversation.scope", conversation_id: "c1", scope: { network_access: "off" },
    });
    expect(scope).toEqual({ type: "conversation.scope", conversation_id: "c1", scope: { network_access: "off" } });
    if (!scope) throw new Error("Falta el alcance de la conversación");
    applyEvent(scope);
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Permisos y aprobaciones" }));
    const select = screen.getByRole<HTMLSelectElement>("combobox", { name: "Acceso web de la conversación" });
    expect(select.value).toBe("off");
    expect(select.disabled).toBe(false);
    fireEvent.change(select, { target: { value: "docs" } });
    expect(sendChat).toHaveBeenCalledWith("c1", "/web docs", []);
    expect(select.value).toBe("off");
  });

  it("Nube y privacidad: en Automático el envío a la nube no pide aprobación y no hay interruptores", () => {
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Nube y privacidad" }));
    expect(screen.getByText(/en Automático el envío a la nube no pide aprobación/u)).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("muestra la versión de package y protocolo del bridge", () => {
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Acerca de Nexo" }));
    const pkg = JSON.parse(source("package.json")) as { version: string };
    expect(screen.getByText(pkg.version)).toBeTruthy();
    expect(screen.getByText(`nexo.desktop_bridge · ${PROTOCOL_VERSION}`)).toBeTruthy();
  });

  it("General ofrece la palabra de confirmación del borrado: activada de inicio y se puede apagar y volver a encender", () => {
    useUiStore.setState({ prefs: { ...DEFAULT_PREFS } });
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "General" }));
    expect(screen.getByRole("heading", { name: "Conversaciones" })).toBeTruthy();
    const toggle = screen.getByRole("switch", { name: "Pedir una palabra para borrar" }) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    fireEvent.click(toggle);
    expect(useUiStore.getState().prefs.confirmDeletePhrase).toBe(false);
    fireEvent.click(toggle);
    expect(useUiStore.getState().prefs.confirmDeletePhrase).toBe(true);
  });

  it("Licencia y Actualizaciones dicen dónde se gestionan y llevan a su tarjeta de Diagnóstico", () => {
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Actualizaciones" }));
    // Ya no se afirma que el bridge no pueda buscar o instalar actualizaciones: el canal vive en Diagnóstico.
    expect(screen.queryByText(/no está disponible en el bridge/u)).toBeNull();
    expect(screen.getByText(/Nexo no se actualiza solo ni usa la red por su cuenta/u)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Abrir las actualizaciones en Diagnóstico" }));
    expect(useUiStore.getState().route).toBe("diagnostics");
    expect(useUiStore.getState().diagnosticsFocus).toBe("updates");

    useUiStore.setState({ route: "settings", diagnosticsFocus: null });
    fireEvent.click(screen.getByRole("button", { name: "Licencia" }));
    expect(screen.queryByText(/No hay información de licencia/u)).toBeNull();
    expect(screen.getByText(/La licencia de Nexo se consulta e importa desde Diagnóstico/u)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Abrir la licencia en Diagnóstico" }));
    expect(useUiStore.getState().route).toBe("diagnostics");
    expect(useUiStore.getState().diagnosticsFocus).toBe("license");
    useUiStore.setState({ route: "settings", diagnosticsFocus: null });
  });

  it("Credenciales lleva a Modelos", () => {
    const navigate = vi.fn();
    useUiStore.setState({ navigate });
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Credenciales y claves" }));
    expect(navigate).toHaveBeenCalledWith("models");
  });

  it("la entrada Aislamiento de ejecución abre los controles reales con lectura isolation.get", async () => {
    const listeners = new Set<(event: BridgeEvent) => void>();
    const request = vi.fn((_conversation: string, _kind: string, _args: Record<string, unknown>, id: string) => id);
    const isolation: IsolationView = {
      preferences: { mode: "untrusted_only", provider: "auto", image: "python:3.12-slim", memory: "2g", cpus: "2", pids_limit: 256, session: "oneshot", host_on_approval: false },
      status: { kind: "none", provider: "none", available: false, real: false, can_execute: false, wrapper_ready: false, reason: "no se detecto un tier de aislamiento real", risk_profile: null },
      restart_required: false,
      env_locked: [],
    };
    useNexoStore.setState({ sidecarState: "ready", capabilities: { features: { isolation_settings: 1 } } } as never);
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", conversations: [summary], active_conversation_id: "c1" });
    (globalThis as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
      requestIsolation: request as never,
      onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; },
      onSidecarState: () => () => {},
    };
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Aislamiento de ejecución" }));
    // El placeholder falso ("el bridge no expone controles") desaparece.
    expect(screen.queryByText(/No hay controles de aislamiento configurables/)).toBeNull();
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    expect(request.mock.calls[0].slice(0, 3)).toEqual(["c1", "isolation.get", {}]);
    const [conversation, , , id] = request.mock.calls[0];
    const event: BridgeEvent = { type: "isolation.changed", id, conversation_id: conversation, isolation };
    act(() => { useNexoStore.getState().applyEvent(event); for (const receive of listeners) receive(event); });
    expect(await screen.findByRole("radiogroup", { name: "Cuándo aislar" })).toBeTruthy();
  });

  it("sin conversación la entrada Aislamiento es honesta y el hint ES/EN conserva el fail-closed con la excepción del opt-in", () => {
    const original = i18n.language;
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Aislamiento de ejecución" }));
    expect(screen.getByText("Abre una conversación para consultar el aislamiento.")).toBeTruthy();
    expect(screen.getByText(/Con aislamiento real disponible, un repositorio no confiable corre dentro de él/)).toBeTruthy();
    expect(screen.getByText(/Sin aislamiento disponible, sus comandos requieren aprobación explícita y pueden ejecutarse en tu equipo tras aprobarlos/)).toBeTruthy();
    cleanup();
    act(() => setLanguage("en"));
    render(<SettingsScreen />);
    fireEvent.click(screen.getByRole("button", { name: "Execution isolation" }));
    expect(screen.getByText("Open a conversation to read the isolation settings.")).toBeTruthy();
    expect(screen.getByText(/With real isolation available, an untrusted repository runs inside it/)).toBeTruthy();
    expect(screen.getByText(/Without available isolation, its commands require explicit approval and may run on your machine after you approve them/)).toBeTruthy();
    act(() => setLanguage(original === "en" ? "en" : "es"));
  });
});
