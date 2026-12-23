import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { ActivityMark, Button, Chip, Icon, IconButton, Kbd, Pill } from "./index";

beforeAll(() => setLanguage("es"));
afterEach(cleanup);

describe("Icon y ActivityMark", () => {
  it("el icono es decorativo salvo que reciba label", () => {
    const { container, rerender } = render(<Icon name="chat" />);
    const svg = container.querySelector("svg")!;
    expect(svg.getAttribute("class")).toBe("ic");
    expect(svg.getAttribute("viewBox")).toBe("0 0 24 24");
    expect(svg.getAttribute("aria-hidden")).toBe("true");
    expect(svg.querySelector("path")!.getAttribute("d")).toBeTruthy();

    rerender(<Icon name="chat" size="l" label="Conversaciones" />);
    const labelled = screen.getByRole("img", { name: "Conversaciones" });
    expect(labelled.getAttribute("class")).toBe("ic l");
    expect(labelled.getAttribute("aria-hidden")).toBeNull();

    rerender(<Icon name="chat" size="s" />);
    expect(container.querySelector("svg")!.getAttribute("class")).toBe("ic s");
  });

  it("ActivityMark pinta los dos nodos y la linea con las clases de marca", () => {
    const { container, rerender } = render(<ActivityMark />);
    const svg = container.querySelector("svg")!;
    expect(svg.getAttribute("class")).toBe("ic nl");
    expect(svg.querySelectorAll("circle")).toHaveLength(2);
    expect(svg.querySelector("circle.n2")).not.toBeNull();
    expect(svg.querySelector("line")).not.toBeNull();
    expect(svg.getAttribute("aria-hidden")).toBe("true");

    rerender(<ActivityMark label="Trabajando" />);
    expect(screen.getByRole("img", { name: "Trabajando" })).toBeTruthy();
  });
});

describe("Pill y Kbd", () => {
  it("Pill aplica el tono y Kbd la clase kbd", () => {
    render(
      <>
        <Pill tone="ok">Listo</Pill>
        <Pill>Neutro</Pill>
        <Kbd>Ctrl B</Kbd>
      </>,
    );
    expect(screen.getByText("Listo").className).toBe("pill ok");
    expect(screen.getByText("Neutro").className).toBe("pill mut");
    const kbd = screen.getByText("Ctrl B");
    expect(kbd.tagName).toBe("KBD");
    expect(kbd.className).toBe("kbd");
  });
});

describe("Button", () => {
  it("mapea variante y tamano a las clases del sistema", () => {
    render(
      <>
        <Button>Normal</Button>
        <Button variant="primary">Primario</Button>
        <Button variant="ghost" size="sm">Fantasma</Button>
        <Button variant="danger">Peligro</Button>
        <Button variant="danger" solid>Borrar</Button>
      </>,
    );
    expect(screen.getByRole("button", { name: "Normal" }).className).toBe("btn");
    expect(screen.getByRole("button", { name: "Primario" }).className).toBe("btn pri");
    expect(screen.getByRole("button", { name: "Fantasma" }).className).toBe("btn ghost sm");
    expect(screen.getByRole("button", { name: "Peligro" }).className).toBe("btn danger");
    expect(screen.getByRole("button", { name: "Borrar" }).className).toBe("btn danger pri");
  });

  it("muestra el icono inicial y dispara onPress; deshabilitado no dispara", () => {
    const onPress = vi.fn();
    const { rerender } = render(<Button icon="plus" onPress={onPress}>Nueva</Button>);
    const button = screen.getByRole("button", { name: "Nueva" });
    expect(button.firstElementChild!.tagName.toLowerCase()).toBe("svg");
    fireEvent.click(button);
    expect(onPress).toHaveBeenCalledTimes(1);

    rerender(<Button isDisabled onPress={onPress}>Nueva</Button>);
    fireEvent.click(screen.getByRole("button", { name: "Nueva" }));
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe("IconButton", () => {
  it("usa label como nombre accesible y clase ib/xs", () => {
    render(<IconButton icon="sidebar" label="Barra lateral" size="xs" />);
    const button = screen.getByRole("button", { name: "Barra lateral" });
    expect(button.className).toBe("ib xs");
    expect(button.getAttribute("aria-pressed")).toBeNull();
  });

  it("refleja pressed en aria-pressed y en la clase on", () => {
    const { rerender } = render(<IconButton icon="sidebar" label="Barra lateral" pressed />);
    let button = screen.getByRole("button", { name: "Barra lateral" });
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(button.className).toContain("on");

    rerender(<IconButton icon="sidebar" label="Barra lateral" pressed={false} />);
    button = screen.getByRole("button", { name: "Barra lateral" });
    expect(button.getAttribute("aria-pressed")).toBe("false");
    expect(button.className).not.toContain("on");
  });

  it("el badge se pinta y se anade al nombre accesible; 0 no pinta nada", () => {
    const { container, rerender } = render(<IconButton icon="bell" label="Bandeja" badge={3} />);
    const badge = container.querySelector(".badge")!;
    expect(badge.textContent).toBe("3");
    expect(badge.getAttribute("aria-hidden")).toBe("true");
    expect(screen.getByRole("button", { name: "Bandeja (3)" })).toBeTruthy();

    rerender(<IconButton icon="bell" label="Bandeja" badge={0} />);
    expect(container.querySelector(".badge")).toBeNull();
    expect(screen.getByRole("button", { name: "Bandeja" })).toBeTruthy();
  });

  it("muestra el tooltip con atajo al enfocar con teclado y lo vincula al boton", async () => {
    render(<IconButton icon="sidebar" label="Barra lateral" shortcut="Ctrl B" />);
    fireEvent.keyDown(document.body, { key: "Tab" });
    screen.getByRole("button", { name: "Barra lateral" }).focus();
    const tooltip = await screen.findByRole("tooltip");
    expect(tooltip.className).toContain("tip");
    expect(tooltip.textContent).toContain("Barra lateral");
    const kbd = tooltip.querySelector("kbd.kbd")!;
    expect(kbd.textContent).toBe("Ctrl B");
    expect(screen.getByRole("button", { name: "Barra lateral" }).getAttribute("aria-describedby")).toBe(tooltip.id);
  });

  it("sin tooltip ni atajo no renderiza tooltip", () => {
    render(<IconButton icon="sidebar" label="Barra lateral" />);
    fireEvent.keyDown(document.body, { key: "Tab" });
    screen.getByRole("button", { name: "Barra lateral" }).focus();
    expect(screen.queryByRole("tooltip")).toBeNull();
  });
});

describe("Chip", () => {
  it("renderiza icono, texto con elipsis y chevron de menu", () => {
    const { container } = render(
      <Chip icon="folder" menu flat on>
        Nexo
      </Chip>,
    );
    const chip = screen.getByRole("button", { name: "Nexo" });
    expect(chip.className).toBe("chip flat on");
    expect(chip.querySelector("span.t")!.textContent).toBe("Nexo");
    expect(container.querySelectorAll("svg")).toHaveLength(2);
  });

  it("sin menu ni icono solo tiene el texto", () => {
    const { container } = render(<Chip>Plan</Chip>);
    expect(container.querySelectorAll("svg")).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Plan" }).className).toBe("chip");
  });
});
