import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { Segmented, Switch, Tab, TabList, TabPanel, Tabs } from "./index";

beforeAll(() => setLanguage("es"));
afterEach(cleanup);

function Sample({ iconOnly = false }: { iconOnly?: boolean }) {
  return (
    <Tabs defaultSelectedKey="files">
      <TabList aria-label="Paneles" iconOnlyUnlessSelected={iconOnly}>
        <Tab id="files" label="Archivos" icon="folder" count={3} />
        <Tab id="diff" label="Cambios" icon="diff" />
        <Tab id="term" label="Terminal" icon="terminal" count={2} />
      </TabList>
      <TabPanel id="files">Panel archivos</TabPanel>
      <TabPanel id="diff">Panel cambios</TabPanel>
      <TabPanel id="term">Panel terminal</TabPanel>
    </Tabs>
  );
}

describe("Tabs", () => {
  it("renderiza roles, clases .tabb y contador .cnt, y muestra solo el panel activo", () => {
    const { container } = render(<Sample />);
    const list = screen.getByRole("tablist", { name: "Paneles" });
    expect(list.className).toContain("tabs");
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(3);
    for (const tab of tabs) expect(tab.className).toContain("tabb");
    expect(screen.getByRole("tab", { name: /Archivos/ }).getAttribute("aria-selected")).toBe("true");
    expect(container.querySelectorAll(".cnt")).toHaveLength(2);
    expect(container.querySelector(".cnt")!.textContent).toBe("3");
    expect(screen.getByRole("tabpanel").textContent).toBe("Panel archivos");
  });

  it("cambia de tab al hacer clic y con flechas del teclado", async () => {
    render(<Sample />);
    fireEvent.click(screen.getByRole("tab", { name: "Cambios" }));
    expect(screen.getByRole("tab", { name: "Cambios" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tabpanel").textContent).toBe("Panel cambios");

    const diff = screen.getByRole("tab", { name: "Cambios" });
    diff.focus();
    fireEvent.keyDown(diff, { key: "ArrowRight" });
    await waitFor(() => expect(screen.getByRole("tabpanel").textContent).toBe("Panel terminal"));
    expect(screen.getByRole("tab", { name: /Terminal/ }).getAttribute("aria-selected")).toBe("true");
  });

  it("iconOnlyUnlessSelected oculta la etiqueta salvo en el tab seleccionado y la deja en aria-label", () => {
    render(<Sample iconOnly />);
    const files = screen.getByRole("tab", { name: "Archivos (3)" });
    expect(files.textContent).toContain("Archivos");
    expect(files.getAttribute("aria-selected")).toBe("true");

    const diff = screen.getByRole("tab", { name: "Cambios" });
    expect(diff.textContent).toBe("");
    expect(diff.querySelector("svg")).not.toBeNull();
    const term = screen.getByRole("tab", { name: "Terminal (2)" });
    expect(term.textContent).toBe("");
    expect(term.querySelector(".cnt")).toBeNull();

    fireEvent.click(diff);
    expect(screen.getByRole("tab", { name: "Cambios" }).textContent).toBe("Cambios");
    expect(screen.getByRole("tab", { name: "Archivos (3)" }).textContent).toBe("");
  });
});

describe("Segmented", () => {
  const options = [
    { id: "light", label: "Claro" },
    { id: "dark", label: "Oscuro" },
    { id: "system", label: "Sistema" },
  ] as const;

  function Harness({ onChange }: { onChange?: (value: string) => void }) {
    const [value, setValue] = useState<(typeof options)[number]["id"]>("system");
    return (
      <Segmented
        aria-label="Tema"
        options={options}
        value={value}
        onChange={(next) => {
          setValue(next);
          onChange?.(next);
        }}
      />
    );
  }

  it("es un grupo etiquetado .seg con la opcion actual marcada", () => {
    const { container } = render(<Harness />);
    const group = screen.getByRole("radiogroup", { name: "Tema" });
    expect(group.className).toContain("seg");
    expect(container.querySelectorAll("[role=radio]")).toHaveLength(3);
    expect(screen.getByRole("radio", { name: "Sistema" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("radio", { name: "Claro" }).getAttribute("aria-checked")).toBe("false");
  });

  it("cambia de opcion con clic y notifica; volver a pulsar la activa no la vacia", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    fireEvent.click(screen.getByRole("radio", { name: "Oscuro" }));
    expect(onChange).toHaveBeenCalledWith("dark");
    expect(screen.getByRole("radio", { name: "Oscuro" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("radio", { name: "Sistema" }).getAttribute("aria-checked")).toBe("false");

    fireEvent.click(screen.getByRole("radio", { name: "Oscuro" }));
    expect(screen.getByRole("radio", { name: "Oscuro" }).getAttribute("aria-checked")).toBe("true");
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("una opcion iconOnly conserva su nombre accesible", () => {
    render(
      <Segmented
        aria-label="Vista"
        value="list"
        onChange={() => undefined}
        options={[
          { id: "list", label: "Lista", icon: "menu", iconOnly: true },
          { id: "grid", label: "Cuadricula", icon: "library", iconOnly: true },
        ]}
      />,
    );
    const list = screen.getByRole("radio", { name: "Lista" });
    expect(list.textContent).toBe("");
    expect(list.querySelector("svg")).not.toBeNull();
  });
});

describe("Switch", () => {
  it("expone role switch con etiqueta, refleja data-selected en el indicador y alterna con clic", () => {
    const onChange = vi.fn();
    const { container } = render(<Switch label="Notificaciones" onChange={onChange} />);
    const control = screen.getByRole("switch", { name: "Notificaciones" }) as HTMLInputElement;
    const indicator = container.querySelector(".sw")!;
    expect(control.checked).toBe(false);
    expect(indicator.hasAttribute("data-selected")).toBe(false);

    fireEvent.click(control);
    expect(onChange).toHaveBeenCalledWith(true);
    expect(control.checked).toBe(true);
    expect(container.querySelector(".sw")!.hasAttribute("data-selected")).toBe(true);
  });

  it("controlado y deshabilitado expone el estado", () => {
    const { container } = render(<Switch aria-label="Modo" isSelected isDisabled />);
    const control = screen.getByRole("switch", { name: "Modo" }) as HTMLInputElement;
    expect(control.checked).toBe(true);
    expect(control.disabled).toBe(true);
    expect(container.querySelector(".sw")!.hasAttribute("data-selected")).toBe(true);
    // jsdom despacha clics sobre inputs deshabilitados (un navegador real no): solo se comprueba el estado.
    expect(control.closest("label")!.hasAttribute("data-disabled")).toBe(true);
  });
});
