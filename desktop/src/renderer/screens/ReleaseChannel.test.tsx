import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, ReleaseChannelResult } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { useUiStore } from "../uiStore";
import { ReleaseChannel } from "./ReleaseChannel";
import { RuntimeDiagnosticsScreen } from "./RuntimeDiagnosticsScreen";

const candidate = {
  repository: "owner/nexo", version: "1.2.0", release_url: "https://github.com/owner/nexo/releases/tag/v1.2.0",
  asset_name: "Nexo Desktop-1.2.0-x64.exe", size: 161_926_057, sha256: "a".repeat(64), target: "windows-x64",
} as const;
const outcome = (extra: Partial<ReleaseChannelResult> = {}): ReleaseChannelResult => ({
  operation: "check", status: "available", reason: null, candidate, destination: null, download: null, approval_id: null, confirmation_token: null, expires_at: null, ...extra,
});
const approval = outcome({ operation: "prepare_download", status: "approval_required", destination: "C:\\Descargas", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", expires_at: "2099-01-01T00:00:00Z" });
const downloaded = outcome({ operation: "download", status: "downloaded", download: { path: "C:\\Descargas\\Nexo Desktop-1.2.0-x64.exe", sha256: "a".repeat(64), size: 161_926_057 } });

const listeners = new Set<(event: BridgeEvent) => void>();
const requestView = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const pick = vi.fn(async (_conversation: string, _id: string): Promise<true | null> => true);
const emit = (id: string, result: ReleaseChannelResult, conversation = "a") =>
  act(() => { for (const receive of listeners) receive({ type: "release.channel.result", id, conversation_id: conversation, result } as BridgeEvent); });
const idOf = (call: number) => requestView.mock.calls[call][2];
const TITLE = "Canal de actualizaciones";

function setup(platform: NexoBridgeApi["platform"] = "win32", features: Record<string, number> = { release_channel: 1 }) {
  setLanguage("es"); listeners.clear(); requestView.mockClear(); pick.mockClear(); pick.mockResolvedValue(true);
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, messages: [], logs: [], activities: [], capabilities: { features } as never });
  const summary: ConversationSummary = { conversation_id: "a", title: "a", project_id: "p".repeat(24), primary_working_directory: "/repo", permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle" } as ConversationSummary;
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requestView as never, pickReleaseDownload: pick as never, platform, listCommands: vi.fn(), requestStatus: vi.fn(), listCredentials: vi.fn(), requestConversation: vi.fn(),
    onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
  };
}
/** La tarjeta nace plegada: se abre con su encabezado, como haria una persona. */
const unfold = () => fireEvent.click(screen.getByRole("button", { name: TITLE }));
const type = (repository: string) => fireEvent.change(screen.getByLabelText("Repositorio de GitHub"), { target: { value: repository } });
const search = () => screen.getByRole("button", { name: "Buscar actualización" });
async function found() {
  unfold();
  type("owner/nexo");
  fireEvent.click(search());
  await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
  emit(idOf(0), outcome());
  await screen.findByText("Hay una versión nueva: 1.2.0");
}
beforeEach(() => setup());
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("Canal de actualizaciones", () => {
  it("nace plegado, sin usar la red ni proponer ningún repositorio, y explica en una línea lo que hace", () => {
    render(<ReleaseChannel conversationId="a" />);
    const trigger = screen.getByRole("button", { name: TITLE });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Busca versiones nuevas en el repositorio de GitHub que tú elijas. No consulta nada por su cuenta.")).toBeTruthy();
    expect(screen.getByText("Sin comprobar")).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Repositorio de GitHub" })).toBeNull();
    expect(requestView).not.toHaveBeenCalled();
    expect(pick).not.toHaveBeenCalled();
  });

  it.each([["updates", "true"], ["license", "false"]] as const)("llegar desde Ajustes (%s): abierto = %s", (focus, expanded) => {
    useUiStore.setState({ diagnosticsFocus: focus });
    try {
      render(<ReleaseChannel conversationId="a" />);
      expect(screen.getByRole("button", { name: TITLE }).getAttribute("aria-expanded")).toBe(expanded);
    } finally {
      useUiStore.setState({ diagnosticsFocus: null });
    }
  });

  it("al abrirlo no hay repositorio por defecto, el aviso es visible y solo se busca con owner/repo válido", () => {
    render(<ReleaseChannel conversationId="a" />);
    unfold();
    expect((screen.getByLabelText("Repositorio de GitHub") as HTMLInputElement).value).toBe("");
    expect(screen.getByText(/No hay ningún repositorio predeterminado/u)).toBeTruthy();
    expect(search().hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("note").textContent).toMatch(/no demuestra quién lo publicó/u);
    expect(screen.getByText("Solo se descarga; no se instala")).toBeTruthy();
    for (const bad of ["owner", "owner/", "a/b/c", "https://github.com/o/r", "../x"]) {
      type(bad);
      expect(screen.getByText("Escribe el repositorio con el formato propietario/nombre.")).toBeTruthy();
      expect(screen.getByLabelText("Repositorio de GitHub").getAttribute("aria-invalid")).toBe("true");
      expect(search().hasAttribute("disabled")).toBe(true);
    }
    expect(requestView).not.toHaveBeenCalled();
    expect(pick).not.toHaveBeenCalled();
  });

  it("busca con el repositorio elegido, sin destino, versión ni rutas, y detalla el candidato", async () => {
    render(<ReleaseChannel conversationId="a" />);
    unfold();
    type("  owner/nexo ");
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0].slice(0, 2)).toEqual(["a", "release.channel"]);
    expect(requestView.mock.calls[0][3]).toEqual({ operation: "check", repository: "owner/nexo" });
    expect(screen.getAllByText("Buscando…").length).toBeGreaterThan(0);
    emit(idOf(0), outcome(), "otra");
    expect(screen.queryByText("Hay una versión nueva: 1.2.0")).toBeNull();
    emit(idOf(0), outcome());
    expect(await screen.findByText("Hay una versión nueva: 1.2.0")).toBeTruthy();
    expect(screen.getByText("Nueva versión 1.2.0")).toBeTruthy(); // estado visible también con la tarjeta plegada
    expect(screen.getByText("Nexo Desktop-1.2.0-x64.exe")).toBeTruthy();
    expect(screen.getByText("154,4 MiB")).toBeTruthy();
    expect(screen.getByText("a".repeat(64))).toBeTruthy();
    expect(screen.getByText("windows-x64")).toBeTruthy();
    const link = screen.getByRole("link", { name: "Ver la publicación en GitHub" });
    expect(link.getAttribute("href")).toBe(candidate.release_url);
    expect(link.getAttribute("rel")).toBe("noreferrer noopener");
    expect(pick).not.toHaveBeenCalled();
  });

  it("explica que no hay novedad y traduce los fallos sin mostrar texto de red", async () => {
    render(<ReleaseChannel conversationId="a" />);
    unfold();
    type("owner/nexo");
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    emit(idOf(0), outcome({ status: "current", candidate: null }));
    expect(await screen.findByText("No hay ninguna versión más reciente que la instalada.")).toBeTruthy();
    expect(screen.getByText("Al día")).toBeTruthy();
    const cases: Array<[string, RegExp]> = [
      ["repository_not_found", /No se encontró el repositorio/u], ["rate_limited", /limitado las consultas/u], ["network_unreachable", /No se pudo conectar con GitHub/u],
      ["asset_missing", /no incluye el instalador/u], ["inventado_por_el_host", /La operación no se completó/u],
    ];
    for (const [index, [reason, text]] of cases.entries()) {
      await waitFor(() => expect(search().hasAttribute("disabled")).toBe(false));
      fireEvent.click(search());
      await waitFor(() => expect(requestView).toHaveBeenCalledTimes(index + 2));
      emit(idOf(index + 1), outcome({ status: "failed", reason, candidate: null }));
      expect((await screen.findByRole("alert")).textContent).toMatch(text);
      expect(screen.getByText("Error")).toBeTruthy();
      expect(screen.queryByText("No hay ninguna versión más reciente que la instalada.")).toBeNull();
    }
  });

  it("descarga con carpeta del diálogo nativo, aprobación escrita y resultado con ruta y SHA-256", async () => {
    render(<ReleaseChannel conversationId="a" />);
    await found();
    fireEvent.click(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }));
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(1));
    expect(requestView).toHaveBeenCalledTimes(1); // la ruta nace en main: el renderer no pide nada por su cuenta
    const pickId = pick.mock.calls[0][1];
    expect(pick.mock.calls[0][0]).toBe("a");
    emit(pickId, approval);
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toMatch(/Nexo Desktop-1\.2\.0-x64\.exe/u);
    expect(dialog.textContent).toMatch(/154,4 MiB/u);
    expect(dialog.textContent).toMatch(/C:\\Descargas/u);
    expect(dialog.textContent).toMatch(/No se ejecutará/u);
    expect(dialog.textContent).toContain("a".repeat(64));
    const confirm = within(dialog).getByRole("button", { name: "Descargar" });
    expect(confirm.hasAttribute("disabled")).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "download 1.2.0" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1][3]).toEqual({ operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: true });
    expect(await screen.findByText(/Descargando y verificando/u)).toBeTruthy();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    emit(idOf(1), downloaded);
    expect(await screen.findByText("Instalador descargado y verificado.")).toBeTruthy();
    expect(screen.getByText("Descargado")).toBeTruthy();
    expect(screen.getByText("C:\\Descargas\\Nexo Desktop-1.2.0-x64.exe")).toBeTruthy();
    expect(screen.getByText("a".repeat(64))).toBeTruthy();
    expect(screen.getByText(/El instalador no se ha ejecutado/u)).toBeTruthy();
    expect(requestView).toHaveBeenCalledTimes(2); // ninguna petición de cancelación tras confirmar
  });

  it("cancelar el diálogo nativo no pide nada ni muestra error", async () => {
    render(<ReleaseChannel conversationId="a" />);
    await found();
    pick.mockResolvedValueOnce(null);
    fireEvent.click(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }));
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }).hasAttribute("disabled")).toBe(false));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(requestView).toHaveBeenCalledTimes(1);
  });

  it("cerrar la confirmación libera la aprobación del host y no descarga", async () => {
    render(<ReleaseChannel conversationId="a" />);
    await found();
    fireEvent.click(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }));
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(1));
    emit(pick.mock.calls[0][1], approval);
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1][3]).toEqual({ operation: "download", approval_id: "hgrant_1", confirmation_token: "download 1.2.0", approved: false });
    expect(screen.queryByText(/Descargando y verificando/u)).toBeNull();
  });

  it("un fallo del host al preparar o descargar se muestra en cerrado y permite reintentar", async () => {
    render(<ReleaseChannel conversationId="a" />);
    await found();
    fireEvent.click(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }));
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(1));
    emit(pick.mock.calls[0][1], outcome({ operation: "prepare_download", status: "failed", reason: "destination_exists", candidate: null }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Ya existe un archivo con ese nombre/u);
    fireEvent.click(screen.getByRole("button", { name: "Elegir carpeta y descargar…" }));
    await waitFor(() => expect(pick).toHaveBeenCalledTimes(2));
    emit(pick.mock.calls[1][1], approval);
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "download 1.2.0" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Descargar" }));
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    emit(idOf(1), outcome({ operation: "download", status: "failed", reason: "checksum_mismatch", candidate: null }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/El SHA-256 no coincide/u);
  });

  it("ofrece .deb solo en Linux y lo envía como formato explícito", async () => {
    render(<ReleaseChannel conversationId="a" />);
    unfold();
    expect(screen.queryByLabelText("Formato del instalador (Linux)")).toBeNull();
    cleanup();
    setup("linux");
    render(<ReleaseChannel conversationId="a" />);
    unfold();
    const select = screen.getByLabelText("Formato del instalador (Linux)") as HTMLSelectElement;
    expect(select.value).toBe("appimage");
    type("owner/nexo");
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    expect(requestView.mock.calls[0][3]).toEqual({ operation: "check", repository: "owner/nexo" });
    emit(idOf(0), outcome({ status: "current", candidate: null }));
    await screen.findByText("No hay ninguna versión más reciente que la instalada.");
    fireEvent.change(select, { target: { value: "deb" } });
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    expect(requestView.mock.calls[1][3]).toEqual({ operation: "check", repository: "owner/nexo", package_format: "deb" });
  });

  it("plegar la tarjeta no pierde el candidato ni lo escrito", async () => {
    render(<ReleaseChannel conversationId="a" />);
    await found();
    unfold(); // plegar
    expect(screen.queryByRole("link", { name: "Ver la publicación en GitHub" })).toBeNull();
    expect(screen.getByText("Nueva versión 1.2.0")).toBeTruthy();
    unfold(); // abrir otra vez
    expect(screen.getByRole("link", { name: "Ver la publicación en GitHub" })).toBeTruthy();
    expect((screen.getByLabelText("Repositorio de GitHub") as HTMLInputElement).value).toBe("owner/nexo");
  });

  it("descarta un resultado inválido o de otra operación y limpia al desmontar", async () => {
    const view = render(<ReleaseChannel conversationId="a" />);
    unfold();
    type("owner/nexo");
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(1));
    emit(idOf(0), outcome({ operation: "download", status: "downloaded", download: downloaded.download }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/La operación no se completó/u);
    fireEvent.click(search());
    await waitFor(() => expect(requestView).toHaveBeenCalledTimes(2));
    view.unmount();
    expect(listeners.size).toBe(0);
    emit(idOf(1), outcome());
  });
});

describe("Licencia y actualizaciones en Diagnóstico", () => {
  it("solo aparece con una feature de mantenimiento y no consulta nada al abrir", async () => {
    setup("win32", { diagnostics_view: 1 });
    render(<RuntimeDiagnosticsScreen />);
    await waitFor(() => expect(requestView.mock.calls.some((call) => call[1] === "diagnostics.get")).toBe(true));
    expect(screen.queryByRole("heading", { name: "Licencia y actualizaciones" })).toBeNull();
    cleanup();
    setup("win32", { diagnostics_view: 1, release_channel: 1 });
    render(<RuntimeDiagnosticsScreen />);
    expect(await screen.findByRole("heading", { name: "Licencia y actualizaciones" })).toBeTruthy();
    expect(screen.getByRole("button", { name: TITLE })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Licencia" })).toBeNull();
    expect(requestView.mock.calls.filter((call) => call[1] === "release.channel")).toEqual([]);
    expect(pick).not.toHaveBeenCalled();
  });

  it("licencia, runtime y canal viven en la misma columna que el resto de Diagnóstico, en ese orden y plegados", async () => {
    setup("win32", { diagnostics_view: 1, diagnostics_actions: 1, release_channel: 1 });
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { container } = render(<RuntimeDiagnosticsScreen />);
    const heading = await screen.findByRole("heading", { name: "Licencia y actualizaciones" });
    const section = heading.closest("section")!;
    expect(container.querySelector(".page.dg")?.contains(section)).toBe(true);
    const triggers = within(section).getAllByRole("button").filter((button) => button.hasAttribute("aria-expanded"));
    expect(triggers.map((button) => button.textContent?.split("Importa")[0].split("Verifica")[0].split("Busca")[0].trim())).toEqual([
      expect.stringContaining("Licencia"), expect.stringContaining("Actualizaciones locales del runtime"), expect.stringContaining("Canal de actualizaciones"),
    ]);
    expect(triggers.every((button) => button.getAttribute("aria-expanded") === "false")).toBe(true);
    // Las dos tarjetas hermanas no pueden compartir `key` (React avisaría de hijos duplicados u omitidos).
    expect(errors.mock.calls.filter((call) => /same key/u.test(String(call[0])))).toEqual([]);
    errors.mockRestore();
  });
});
