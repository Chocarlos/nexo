import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../../i18n";
import { missionExtras } from "../../i18n/resources/missionExtras";
import { useNexoStore } from "../../store";
import { demoPatches, demoProcesses, demoReport, demoSubagents } from "./demoExtras";
import { baseCommand, commandAvailable } from "./extrasModel";
import {
  BackgroundProcesses, MissionExtras, MissionReportCard, PatchHistory, PullRequestCard, StateViewsNote, SubagentsPanel,
} from "./MissionExtras";

const command = (name: string, available = true) => ({ name, description: "", usage: name, arguments: [], keywords: [], available });

beforeEach(() => {
  setLanguage("es");
  useNexoStore.setState({ commands: [command("/mission"), command("/proc")] });
});
afterEach(() => {
  cleanup();
  useNexoStore.setState({ commands: [] });
});

describe("modelo", () => {
  it("detecta comandos disponibles y su nombre base", () => {
    expect(baseCommand("/mission subagents ")).toBe("/mission");
    expect(commandAvailable([command("/proc")], "/proc")).toBe(true);
    expect(commandAvailable([command("/proc", false)], "/proc")).toBe(false);
    expect(commandAvailable([], "/proc")).toBe(false);
  });
});

describe("sin datos: estado honesto", () => {
  it("las cinco tarjetas con datos declaran No disponible todavia y nunca inventan filas", () => {
    render(<MissionExtras />);
    for (const title of ["Subagentes de la misión", "Informe de la misión", "Procesos de fondo", "Historial de parches aplicados"]) {
      const card = screen.getByRole("region", { name: title });
      expect(within(card).getByText("No disponible todavía")).toBeTruthy();
      expect(within(card).queryByRole("list")).toBeNull();
    }
  });

  it("sin manejador no hay botones de insertar comando", () => {
    render(<MissionExtras />);
    expect(screen.queryByRole("button", { name: /Insertar/ })).toBeNull();
  });

  it("con manejador y comando disponible solo inserta el texto del comando", () => {
    const onInsertCommand = vi.fn();
    render(<MissionExtras onInsertCommand={onInsertCommand} />);
    fireEvent.click(screen.getByRole("button", { name: "Insertar /mission subagents en el mensaje" }));
    fireEvent.click(screen.getByRole("button", { name: "Insertar /mission report en el mensaje" }));
    fireEvent.click(screen.getByRole("button", { name: "Insertar /proc list en el mensaje" }));
    expect(onInsertCommand.mock.calls.map(([text]) => text)).toEqual(["/mission subagents ", "/mission report ", "/proc list"]);
    // El historial de parches no tiene comando asociado.
    const patches = screen.getByRole("region", { name: "Historial de parches aplicados" });
    expect(within(patches).queryByRole("button")).toBeNull();
  });

  it("si el comando no esta en el catalogo lo dice y no ofrece el boton", () => {
    useNexoStore.setState({ commands: [command("/proc", false)] });
    render(<MissionExtras onInsertCommand={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /Insertar \/proc/ })).toBeNull();
    expect(screen.getAllByText(/no está disponible en esta conversación/).length).toBeGreaterThan(0);
  });
});

describe("con snapshot (futuro / demo)", () => {
  it("subagentes: estado por rol y aviso de que los parches no se aplican solos", () => {
    render(<SubagentsPanel snapshot={demoSubagents} />);
    const list = screen.getByRole("list", { name: "Subagentes" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(within(list).getByText("En curso")).toBeTruthy();
    expect(within(list).getByText("Parche propuesto, pendiente de la aprobación de la misión")).toBeTruthy();
    expect(screen.getByText(/nunca se aplican solos/)).toBeTruthy();
  });

  it("informe: lista solo los archivos servidos y muestra Mostrar carpeta solo con manejador", () => {
    const onReveal = vi.fn();
    const { rerender } = render(<MissionReportCard snapshot={{ ...demoReport, files: ["report.md", "timeline.jsonl"] }} />);
    expect(within(screen.getByRole("list", { name: "Archivos del informe" })).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("button")).toBeNull();
    rerender(<MissionReportCard snapshot={demoReport} onReveal={onReveal} />);
    fireEvent.click(screen.getByRole("button", { name: "Mostrar carpeta" }));
    expect(onReveal).toHaveBeenCalledTimes(1);
  });

  it("procesos: detener solo en los que corren, solo con manejador y tras confirmar", async () => {
    const onStop = vi.fn();
    const { rerender } = render(<BackgroundProcesses snapshot={demoProcesses} />);
    expect(screen.queryByRole("button", { name: /Detener/ })).toBeNull();
    rerender(<BackgroundProcesses snapshot={demoProcesses} onStop={onStop} />);
    expect(screen.getAllByRole("button", { name: /Detener/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Detener npm run dev" }));
    // Nunca se detiene sin confirmar.
    expect(onStop).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("¿Detener npm run dev?")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Detener proceso" }));
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onStop).toHaveBeenCalledWith("p1");
    expect(screen.getByText("Código de salida 0")).toBeTruthy();
  });

  it("historial de parches: ids, validacion y revertido, sin contenido", () => {
    render(<PatchHistory snapshot={demoPatches} />);
    const list = screen.getByRole("list", { name: "Parches aplicados" });
    expect(within(list).getByText("patch-0001")).toBeTruthy();
    expect(within(list).getByText("Validación correcta")).toBeTruthy();
    expect(within(list).getByText("Validación fallida")).toBeTruthy();
    expect(within(list).getByText("Revertido")).toBeTruthy();
    expect(within(list).getByText(/· 3 archivos$/)).toBeTruthy();
    expect(within(list).getByText(/· 1 archivo$/)).toBeTruthy();
    expect(screen.getByText(/no el contenido de los archivos/)).toBeTruthy();
  });
});

describe("PR y vistas de estado", () => {
  it("crear PR esta siempre deshabilitado y explica la confirmacion con destino", () => {
    render(<PullRequestCard />);
    const button = screen.getByRole("button", { name: "Crear Pull Request" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText("Sin destino configurado")).toBeTruthy();
    expect(screen.getByText(/confirmación explícita mostrando el destino/)).toBeTruthy();
    fireEvent.click(button);
    cleanup();
    // Aunque algun dia llegue un soporte declarado, este componente no habilita la accion externa.
    render(<PullRequestCard support={{ supported: true, destination: "org/repo" }} />);
    expect((screen.getByRole("button", { name: "Crear Pull Request" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("vistas de estado: el equivalente es Diagnostico", () => {
    const onOpenDiagnostics = vi.fn();
    const { unmount } = render(<StateViewsNote onOpenDiagnostics={onOpenDiagnostics} />);
    fireEvent.click(screen.getByRole("button", { name: "Abrir Diagnóstico" }));
    expect(onOpenDiagnostics).toHaveBeenCalledTimes(1);
    unmount();

    render(<StateViewsNote />);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("textos en ingles y paridad de claves", () => {
    setLanguage("en");
    render(<PullRequestCard />);
    expect(screen.getByRole("button", { name: "Create Pull Request" })).toBeTruthy();
    const keys = (value: unknown, prefix = ""): string[] =>
      value && typeof value === "object"
        ? Object.entries(value).flatMap(([key, child]) => keys(child, prefix ? `${prefix}.${key}` : key)).sort()
        : [prefix];
    expect(keys(missionExtras.en)).toEqual(keys(missionExtras.es));
  });
});
