import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { LibraryScreen } from "./LibraryScreen";
import { useNexoStore } from "../store";
import { i18n } from "../i18n";
import type { PublicCommandDescriptor } from "../../shared/protocol";

const { listCommands } = vi.hoisted(() => ({ listCommands: vi.fn() }));
vi.mock("../bridge", () => ({ getBridge: () => ({ listCommands }) }));

const status: PublicCommandDescriptor = { name: "status", description: "Ver estado del runtime", usage: "/status", arguments: [], keywords: ["estado"], available: true };
const model: PublicCommandDescriptor = { name: "model", description: "Cambiar de modelo", usage: "/model <id>", arguments: ["id"], keywords: ["modelo"], available: false };

function withCommands(commands: PublicCommandDescriptor[]): void {
  useNexoStore.setState({ activeConversationId: "c1", conversationsById: { c1: { commands } } as never });
}

describe("LibraryScreen", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("es");
    useNexoStore.setState({ activeConversationId: null, sidecarState: "ready", conversationsById: {} });
    listCommands.mockClear();
  });
  afterEach(async () => {
    cleanup();
    await i18n.changeLanguage("es");
  });

  it("expone estados vacíos honestos y no ofrece instalar ni activar", () => {
    render(<LibraryScreen />);
    expect(screen.getAllByText("No disponible todavía").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /instalar|activar/i })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByText(/bridge Desktop todavía no expone el catálogo de skills/i)).toBeTruthy();
    expect(screen.getByText("Abre una conversación para consultar el catálogo de comandos del runtime.")).toBeTruthy();
    expect(listCommands).not.toHaveBeenCalled();
  });

  it("solo atribuye al bridge la falta de catálogo cuando el motor está listo y no ofrece la vista", () => {
    const stale = /bridge Desktop todavía no expone|el bridge no ofrece esas operaciones/iu;
    const { rerender } = render(<LibraryScreen unavailable="offline" />);
    expect(screen.getAllByText("El motor local todavía no está listo; el catálogo se pedirá cuando lo esté.")).toHaveLength(5);
    expect(screen.getByText("La instalación y activación se habilitan cuando el catálogo está cargado.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(stale);

    rerender(<LibraryScreen unavailable="noConversation" />);
    expect(screen.getAllByText("Abre una conversación para pedir el catálogo de la biblioteca.")).toHaveLength(5);
    expect(document.body.textContent).not.toMatch(stale);

    rerender(<LibraryScreen unavailable="unsupported" />);
    expect(screen.getByText(/bridge Desktop todavía no expone el catálogo de skills/i)).toBeTruthy();
    expect(screen.getByText("La instalación y activación no están habilitadas porque el bridge no ofrece esas operaciones.")).toBeTruthy();
  });

  it("con la petición en curso o fallida dice qué pasa y no culpa al bridge", () => {
    const catalog = { view: null, loading: true, error: null, togglingSkill: null, onRefresh: vi.fn(), onToggleSkill: vi.fn() };
    const { rerender } = render(<LibraryScreen catalog={catalog} />);
    expect(screen.getAllByText("Pidiendo el catálogo al motor…")).toHaveLength(5);
    // Las cinco secciones del catálogo dicen «Cargando…»; el «No disponible todavía» que queda es el de los comandos sin conversación.
    expect(screen.getAllByText("Cargando…", { selector: ".pill" })).toHaveLength(5);

    rerender(<LibraryScreen catalog={{ ...catalog, loading: false, error: "el motor no respondió a tiempo" }} />);
    expect(screen.getAllByText("El catálogo no llegó. Usa «Actualizar» para reintentarlo.")).toHaveLength(5);
    expect(screen.getByRole("alert").textContent).toContain("el motor no respondió a tiempo");
    expect(document.body.textContent).not.toMatch(/bridge Desktop todavía no expone|el bridge no ofrece esas operaciones/iu);
  });

  it("solicita y muestra el catálogo real de comandos de la conversación activa", () => {
    withCommands([status]);
    render(<LibraryScreen />);
    expect(listCommands).toHaveBeenCalledWith("c1");
    expect(screen.getByText("/status")).toBeTruthy();
    expect(screen.getByText("Ver estado del runtime")).toBeTruthy();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "ausente" } });
    expect(screen.getByText("No hay resultados para esta búsqueda.")).toBeTruthy();
  });

  it("no pide el catálogo mientras el sidecar no está listo", () => {
    useNexoStore.setState({ activeConversationId: "c1", sidecarState: "starting", conversationsById: { c1: { commands: [] } } as never });
    render(<LibraryScreen />);
    expect(listCommands).not.toHaveBeenCalled();
    expect(screen.getByText(/catálogo de esta conversación todavía no ha llegado o está vacío/u)).toBeTruthy();
  });

  it("marca disponibilidad y argumentos tal como los envía el runtime", () => {
    withCommands([status, model]);
    render(<LibraryScreen />);
    expect(screen.getByText("Disponible")).toBeTruthy();
    expect(screen.getByText("No disponible")).toBeTruthy();
    expect(screen.getByText("Argumentos: id")).toBeTruthy();
    expect(screen.getByText("Sin argumentos")).toBeTruthy();
    // La búsqueda cubre descripción y palabras clave.
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "modelo" } });
    expect(screen.queryByText("/status")).toBeNull();
    expect(screen.getByText("/model <id>")).toBeTruthy();
  });

  it("el filtro de secciones muestra solo la elegida y marca aria-current", () => {
    withCommands([status]);
    render(<LibraryScreen />);
    const commandsNav = screen.getByRole("button", { name: /Comandos del runtime/u });
    fireEvent.click(commandsNav);
    expect(commandsNav.getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("heading", { name: "Comandos disponibles en Nexo" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Skills" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Nexo en tus editores (MCP)" })).toBeNull();
  });

  it("se traduce al inglés con las mismas secciones", async () => {
    await i18n.changeLanguage("en");
    render(<LibraryScreen />);
    expect(screen.getByRole("heading", { level: 1, name: "Library" })).toBeTruthy();
    expect(screen.getAllByText("Not available yet").length).toBeGreaterThan(0);
  });
});

describe("reglas de la pantalla Biblioteca", () => {
  const read = (path: string) => readFileSync(resolve(process.cwd(), path), "utf8").replace(/\r\n/g, "\n");

  it("la pantalla real no importa datos de demostración ni primitivas fuera de ../ui", () => {
    const source = read("src/renderer/library/LibraryScreen.tsx");
    expect(source).not.toMatch(/from\s+["'][^"']*demo/u);
    expect(source).not.toMatch(/from\s+["']\.\.\/ui\/[^"']+["']/u);
  });

  it("el CSS usa solo tokens y no anima propiedades de layout", () => {
    const css = read("src/renderer/library/library.css").replace(/\/\*[\s\S]*?\*\//gu, "");
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/iu);
    expect(css).not.toMatch(/transition|animation/u);
  });
});
