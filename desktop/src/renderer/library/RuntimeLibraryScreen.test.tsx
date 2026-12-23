import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, DiagnosticsReport, DiagnosticsView, LibraryView } from "../../shared/protocol";
import { isDiagnosticsView, isLibraryView } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { RuntimeDiagnosticsScreen } from "../screens/RuntimeDiagnosticsScreen";
import { useNexoStore } from "../store";
import { RuntimeLibraryScreen } from "./RuntimeLibraryScreen";

const library = (enabled = true): LibraryView => ({
  project_root: "/repo",
  skills: { invalid: 0, entries: [{ id: "code-review", name: "Revision de codigo", version: "1.0.0", description: "Revisa correctitud", source: "builtin", status: "available",
    reason: null, enabled, digest_sha256: "e".repeat(64), tools: ["read_file"], trust_level: "declarative", allowed_modes: ["REVIEW"] }] },
  extras: { installed: [], catalog: [{ id: "document-conversion", name: "Conversion documental", description: "LibreOffice fijado", size: "~365 MB", platforms: ["windows"],
    integrity: "SHA-256", installation: "nexo extras install <ZIP firmado del extra>", installed: false }] },
  plugins: { entries: [{ id: "p", name: "Plugin raro", version: "0.1", description: "x", status: "quarantined_by_allowlist", reason: "digest fuera de la allowlist",
    digest_sha256: "a".repeat(64), commands: ["/x"], source: "workspace", path: "plugins/p.py" }], allowlist_active: true, workspace_plugins_enabled: true },
  mcp: { protocol_version: "2025-06-18", tools: [{ name: "write_file", description: "Escribe", risk_class: "FILE_WRITE", requires_approval: true }],
    pending_approvals: [], pending_error: null, command: '"python" -m nexo.mcp_server --workspace "/repo" --enable' },
});
const diagnostics = (): DiagnosticsView => ({
  nexo_version: "0.1.0", protocol_version: "0.7.0", project_root: "/repo", data_dir: "/data/p",
  license: { edition: "free", status: "free", source: "default_free", expires_at: null, degraded_to_free: false, enforcement: "advisory" },
  isolation: { available: false, kind: "none", provider: "none", real: false, reason: "sin docker", risk_profile: "default" },
  api: { host: "127.0.0.1", port: 7654, listening: false }, updates: { current_version: "0.1.0", check_available: false },
});

const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: "p".repeat(24), primary_working_directory: `/repo-${id}`, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
// Some probes deliberately send malformed payloads to exercise the view validator.
const emit = (event: Record<string, unknown>) => act(() => { for (const receive of listeners) receive(event as unknown as BridgeEvent); });
const replyTo = (index: number, event: Record<string, unknown>) => {
  const [conversation, , id] = requestView.mock.calls[index];
  emit({ ...event, id, conversation_id: conversation });
};

function setup(features: Record<string, number>) {
  setLanguage("es"); listeners.clear(); requestView.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, messages: [], logs: [], activities: [], capabilities: { features } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a")] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never, listCommands: vi.fn(), requestStatus: vi.fn(), listCredentials: vi.fn(), requestConversation: vi.fn(),
    onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Biblioteca con catálogos del runtime", () => {
  beforeEach(() => setup({ library_view: 1 }));

  it("pinta skills, extras con su comando, plugins en cuarentena y MCP", async () => {
    render(<RuntimeLibraryScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "library.get"]);
    replyTo(0, { type: "library.snapshot", library: library() });
    expect(await screen.findByText("Revision de codigo")).toBeTruthy();
    expect(screen.getByText("nexo extras install <ZIP firmado del extra>")).toBeTruthy();
    expect(screen.getByText("En cuarentena")).toBeTruthy();
    expect(screen.getByText('"python" -m nexo.mcp_server --workspace "/repo" --enable')).toBeTruthy();
    expect(screen.getByText("Requiere aprobación")).toBeTruthy();
    expect(screen.queryByText(/todavía no expone/u)).toBeNull();
  });

  it("desactivar una Skill envía library.skill.set y pinta el estado que confirma el motor", async () => {
    render(<RuntimeLibraryScreen />);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    replyTo(0, { type: "library.snapshot", library: library() });
    fireEvent.click(await screen.findByRole("checkbox", { name: "Desactivar Revision de codigo" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1].slice(1)).toEqual(["library.skill.set", requestView.mock.calls[1][2], { skill_id: "code-review", enabled: false }]);
    replyTo(1, { type: "library.snapshot", library: library(false) });
    expect(await screen.findByRole("checkbox", { name: "Activar Revision de codigo" })).toBeTruthy();
  });

  it("distingue por qué no hay catálogo: motor no listo, sin conversación o vista que el bridge no ofrece", () => {
    useNexoStore.setState({ sidecarState: "starting" });
    const first = render(<RuntimeLibraryScreen />);
    expect(screen.getAllByText("El motor local todavía no está listo; el catálogo se pedirá cuando lo esté.").length).toBeGreaterThan(0);
    first.unmount();

    setup({ library_view: 1 });
    useNexoStore.setState({ activeConversationId: null });
    const second = render(<RuntimeLibraryScreen />);
    expect(screen.getAllByText("Abre una conversación para pedir el catálogo de la biblioteca.").length).toBeGreaterThan(0);
    second.unmount();

    setup({});
    render(<RuntimeLibraryScreen />);
    expect(screen.getByText(/bridge Desktop todavía no expone el catálogo de skills/i)).toBeTruthy();
    expect(requestView).not.toHaveBeenCalled();
  });

  it("el validador rechaza catálogos fuera de contrato y sin la feature no se pide nada", () => {
    expect(isLibraryView(library())).toBe(true);
    expect(isLibraryView({ ...library(), skills: { invalid: 0, entries: [{ ...library().skills.entries[0], enabled: "si" }] } })).toBe(false);
    setup({});
    render(<RuntimeLibraryScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
  });

  it("muestra la autorización y el resultado de los hooks de la conversación", async () => {
    setup({ library_view: 1 });
    render(<RuntimeLibraryScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "library.get")).toBe(true));
    const index = requestView.mock.calls.findIndex((call) => call[1] === "library.get");
    const hook = { id: "read-check", origin: "human", phase: "PreToolUse", status: "ok", digest_sha256: "a".repeat(64),
      authorization: "confirm_strict", approved: true, on_failure: "block", last_status: "ok", last_reason: "",
      last_output: "revision completada", last_run_at: "2026-11-26T12:00:00Z" };
    const hooks = { entries: [hook], truncated: false, error: null };
    expect(isLibraryView({ ...library(), hooks })).toBe(true);
    expect(isLibraryView({ ...library(), hooks: { ...hooks, entries: [{ ...hook, digest_sha256: "invalid" }] } })).toBe(false);
    replyTo(index, { type: "library.snapshot", library: { ...library(), hooks } });
    expect(await screen.findByText("read-check")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hooks" }));
    const section = await screen.findByRole("region", { name: "Hooks del proyecto" });
    expect(within(section).getByText("read-check")).toBeTruthy();
    expect(within(section).getByText(/confirm_strict.*aprobado/)).toBeTruthy();
    expect(within(section).getByText("revision completada")).toBeTruthy();
  });
});

describe("Diagnóstico con estado del producto", () => {
  it("pinta versión, licencia, aislamiento y API; el doctor muestra progreso e informe", async () => {
    setup({ diagnostics_view: 1 });
    render(<RuntimeDiagnosticsScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "diagnostics.get")).toBe(true));
    const index = requestView.mock.calls.findIndex((call) => call[1] === "diagnostics.get");
    replyTo(index, { type: "diagnostics.snapshot", diagnostics: diagnostics() });
    expect(await screen.findByText("Sin aislamiento real")).toBeTruthy();
    expect(screen.getByText("127.0.0.1:7654")).toBeTruthy();
    expect(screen.queryByText("Comprobaciones del entorno (doctor)")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Ejecutar doctor" }));
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "diagnostics.run")).toBe(true));
    const run = requestView.mock.calls.find((call) => call[1] === "diagnostics.run")!;
    expect(run[3]).toEqual({ check: "doctor" });
    emit({ type: "diagnostics.progress", id: run[2], conversation_id: "a", check: { name: "git", status: "OK", message: "git disponible", detail: null, optional: false } });
    expect(await screen.findByText("1 comprobación completada")).toBeTruthy();
    const report: DiagnosticsReport = { kind: "doctor", status: "WARN", json_path: null, markdown_path: null,
      checks: [{ name: "git", status: "OK", message: "git disponible", detail: null, optional: false }, { name: "ollama", status: "WARN", message: "Ollama no responde", detail: null, optional: true }] };
    emit({ type: "diagnostics.report", id: run[2], conversation_id: "a", report });
    const result = await screen.findByRole("region", { name: "Resultado del doctor" });
    expect(within(result).getByText("Ollama no responde")).toBeTruthy();
  });

  it("sin la feature conserva «Todavía no disponible» y no pide nada", () => {
    setup({});
    render(<RuntimeDiagnosticsScreen />);
    expect(requestView).not.toHaveBeenCalled();
    expect(screen.getByText("Comprobaciones del entorno (doctor)")).toBeTruthy();
    expect(isDiagnosticsView(diagnostics())).toBe(true);
    expect(isDiagnosticsView({ ...diagnostics(), api: { host: "0.0.0.0", port: 7654, listening: true } })).toBe(false);
  });
});
