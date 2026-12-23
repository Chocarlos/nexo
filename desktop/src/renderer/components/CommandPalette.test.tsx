import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import "../i18n";
import { CommandPalette, commandQuery, filterPublicCommands } from "./CommandPalette";
import type { PublicCommandDescriptor } from "./experienceTypes";

const COMMANDS: readonly PublicCommandDescriptor[] = [
  { name: "/status", description: "Estado local", usage: "/status", arguments: [], keywords: ["salud"], available: true },
  { name: "/search", description: "Busca archivos", usage: "/search <texto>", arguments: ["texto"], keywords: ["buscar"], available: true },
  { name: "/secret", description: "Interno", usage: "/secret", arguments: [], keywords: [], available: false },
];

describe("command palette search", () => {
  it("solo se activa cuando slash es el primer token", () => {
    expect(commandQuery("/")).toBe("");
    expect(commandQuery("/sta")).toBe("sta");
    expect(commandQuery("hola /sta")).toBeNull();
    expect(commandQuery(" /sta")).toBeNull();
    expect(commandQuery("/status ahora")).toBeNull();
  });

  it("ordena fuzzy de forma determinista y oculta no disponibles", () => {
    expect(filterPublicCommands(COMMANDS, "st").map(({ name }) => name)).toEqual(["/status"]);
    expect(filterPublicCommands(COMMANDS, "salud").map(({ name }) => name)).toEqual(["/status"]);
    expect(filterPublicCommands(COMMANDS, "").map(({ name }) => name)).toEqual(["/status", "/search"]);
  });
});

describe("estado vacio de la paleta", () => {
  const view = (commands: readonly PublicCommandDescriptor[], query: string) =>
    render(<CommandPalette id="p" commands={commands} query={query} activeIndex={0} onActivate={() => undefined} onSelect={() => undefined} />);
  afterEach(cleanup);

  it("distingue un filtro sin coincidencias de un catalogo sin comandos", () => {
    view(COMMANDS, "zzz");
    expect(screen.getByRole("listbox").textContent).toBe("Ningún comando coincide");
    cleanup();
    view([], "zzz");
    expect(screen.getByRole("listbox").textContent).toBe("No hay comandos disponibles");
    cleanup();
    view([COMMANDS[2]], "");
    expect(screen.getByRole("listbox").textContent).toBe("No hay comandos disponibles");
  });
});
