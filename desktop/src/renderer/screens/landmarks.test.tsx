import "../i18n";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GraphScreen } from "../graph/GraphScreen";
import { makeDemoSnapshot } from "../graph/demoGraph";
import { LibraryScreen } from "../library/LibraryScreen";
import { MemoryScreen } from "../memory/MemoryScreen";
import { ReviewScreen } from "../review/ReviewScreen";

vi.mock("../bridge", () => ({ getBridge: () => ({ listCommands: vi.fn() }) }));

afterEach(cleanup);

// El único landmark main de la app es el de AppShell: las pantallas montadas dentro
// no pueden anidar otro (axe: landmark-main-is-top-level, landmark-no-duplicate-main).
const screens: ReadonlyArray<readonly [string, () => JSX.Element]> = [
  ["Grafo", () => <GraphScreen snapshot={makeDemoSnapshot()} storage={{ getItem: () => null, setItem: () => undefined }} />],
  ["Biblioteca", () => <LibraryScreen />],
  ["Memoria", () => <MemoryScreen />],
  ["Revisión", () => <ReviewScreen />],
];

describe("pantallas sin <main> anidado", () => {
  it.each(screens)("%s no declara landmark main y su zona principal tiene nombre", (_name, mount) => {
    const { container } = render(mount());
    expect(container.querySelectorAll("main, [role='main']")).toHaveLength(0);
    expect(screen.queryAllByRole("main")).toHaveLength(0);
    const named = container.querySelectorAll("section[aria-label], section[aria-labelledby]");
    expect(named.length).toBeGreaterThan(0);
    for (const section of Array.from(named)) {
      const labelledBy = section.getAttribute("aria-labelledby");
      if (labelledBy) expect(container.querySelector(`#${CSS.escape(labelledBy)}`)?.textContent?.trim()).toBeTruthy();
    }
  });

  it("la zona principal de Memoria, Biblioteca y Revisión es una región con el nombre de su h1", () => {
    for (const mount of [() => <MemoryScreen />, () => <LibraryScreen />, () => <ReviewScreen />]) {
      const { unmount } = render(mount());
      const h1 = screen.getByRole("heading", { level: 1 });
      const region = screen.getByRole("region", { name: h1.textContent ?? "" });
      expect(region.tagName).toBe("SECTION");
      expect(region.getAttribute("aria-labelledby")).toBe(h1.id);
      unmount();
    }
  });
});
