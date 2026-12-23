import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import {
  Button,
  Chip,
  IconButton,
  Menu,
  MenuButton,
  MenuItem,
  MenuSection,
  MenuSeparator,
  MenuTrigger,
  type Key,
} from "./index";

beforeAll(() => setLanguage("es"));
afterEach(cleanup);

function openWithArrowDown(button: HTMLElement) {
  fireEvent.keyDown(button, { key: "ArrowDown" });
  fireEvent.keyUp(button, { key: "ArrowDown" });
}

describe("MenuButton", () => {
  it("se abre con Enter y con flecha abajo, y expone aria-haspopup/expanded", async () => {
    render(
      <MenuButton trigger={<IconButton icon="dots" label="Mas opciones" />} aria-label="Acciones">
        <MenuItem id="a" label="Renombrar" />
      </MenuButton>,
    );
    const trigger = screen.getByRole("button", { name: "Mas opciones" });
    expect(trigger.getAttribute("aria-haspopup")).toBe("true");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("menu")).toBeNull();

    fireEvent.keyDown(trigger, { key: "Enter" });
    fireEvent.keyUp(trigger, { key: "Enter" });
    const menu = await screen.findByRole("menu");
    expect(menu.className).toContain("menu");
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(menu.closest(".pop")).not.toBeNull();
  });

  it("pinta icono, etiqueta, descripcion y atajo por item, con secciones y separador", async () => {
    render(
      <MenuButton trigger={<Chip menu>Modo</Chip>} aria-label="Modo">
        <MenuSection title="Permisos">
          <MenuItem id="ask" label="Preguntar" description="Pide permiso antes de editar" shortcut="Ctrl 1" icon="hand" />
          <MenuItem id="auto" label="Automatico" description="Edita sin preguntar" shortcut="Ctrl 2" />
        </MenuSection>
        <MenuSeparator />
        <MenuSection title="Otros">
          <MenuItem id="del" label="Eliminar" danger icon="trash" />
        </MenuSection>
      </MenuButton>,
    );
    openWithArrowDown(screen.getByRole("button", { name: "Modo" }));
    const menu = await screen.findByRole("menu");

    const ask = screen.getByRole("menuitem", { name: "Preguntar" });
    expect(ask.className).toContain("mi");
    expect(ask.querySelector(".mi-d")!.textContent).toBe("Pide permiso antes de editar");
    const kbd = ask.querySelector("kbd.kbd.mi-k")!;
    expect(kbd.textContent).toBe("Ctrl 1");
    expect(ask.querySelector("svg")).not.toBeNull();
    expect(ask.className).not.toContain("no-ic");

    const auto = screen.getByRole("menuitem", { name: "Automatico" });
    expect(auto.className).toContain("no-ic");

    expect(screen.getByRole("menuitem", { name: "Eliminar" }).className).toContain("danger");
    const heads = Array.from(menu.querySelectorAll(".mhead.lbl")).map((node) => node.textContent);
    expect(heads).toEqual(["Permisos", "Otros"]);
    expect(menu.querySelector(".msep")).not.toBeNull();
    expect(menu.querySelectorAll("[role=group]")).toHaveLength(2);
  });

  it("la nota de seccion se pinta dentro de la cabecera sin volverla un item", async () => {
    render(
      <MenuButton trigger={<Chip menu>Modo</Chip>}>
        <MenuSection title="Modo de trabajo" note="Aun no disponible" selectedKey="auto">
          <MenuItem id="auto" label="Automatico" />
          <MenuItem id="plan" label="Planificar" isDisabled />
        </MenuSection>
      </MenuButton>,
    );
    openWithArrowDown(screen.getByRole("button", { name: "Modo" }));
    const menu = await screen.findByRole("menu");
    const head = menu.querySelector(".mhead")!;
    expect(head.textContent).toBe("Modo de trabajoAun no disponible");
    expect(head.querySelector(".mhead-note")!.textContent).toBe("Aun no disponible");
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(2);
    expect(screen.getByRole("menuitemradio", { name: "Automatico" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("menuitemradio", { name: "Planificar" }).getAttribute("aria-disabled")).toBe("true");
  });

  it("navega con flechas, activa con Enter, llama onAction con la clave y se cierra", async () => {
    const onAction = vi.fn();
    render(
      <MenuButton trigger={<IconButton icon="dots" label="Mas" />} aria-label="Acciones" onAction={onAction}>
        <MenuItem id="a" label="Renombrar" />
        <MenuItem id="b" label="Archivar" />
      </MenuButton>,
    );
    const trigger = screen.getByRole("button", { name: "Mas" });
    openWithArrowDown(trigger);
    const menu = await screen.findByRole("menu");
    await waitFor(() => expect(document.activeElement?.closest("[role=menu]")).toBe(menu));

    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    await waitFor(() => expect(document.activeElement?.textContent).toContain("Archivar"));
    fireEvent.keyDown(document.activeElement!, { key: "Enter" });
    fireEvent.keyUp(document.activeElement!, { key: "Enter" });

    await waitFor(() => expect(onAction).toHaveBeenCalled());
    expect(onAction.mock.calls[0][0]).toBe("b");
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  });

  it("Escape cierra el menu y devuelve el foco al disparador", async () => {
    render(
      <MenuButton trigger={<IconButton icon="dots" label="Mas" />} aria-label="Acciones">
        <MenuItem id="a" label="Renombrar" />
      </MenuButton>,
    );
    const trigger = screen.getByRole("button", { name: "Mas" });
    trigger.focus();
    openWithArrowDown(trigger);
    await screen.findByRole("menu");
    await waitFor(() => expect(document.activeElement?.closest("[role=menu]")).not.toBeNull());
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("seleccion unica: marca el item seleccionado con check y cambia al elegir otro", async () => {
    function Harness({ onChange }: { onChange: (key: Key) => void }) {
      const [value, setValue] = useState<Key>("medium");
      return (
        <MenuButton
          trigger={<Chip menu>Esfuerzo</Chip>}
          aria-label="Esfuerzo"
          selectedKey={value}
          onSelectedKeyChange={(key) => {
            setValue(key);
            onChange(key);
          }}
        >
          <MenuItem id="low" label="Bajo" />
          <MenuItem id="medium" label="Medio" />
          <MenuItem id="high" label="Alto" />
        </MenuButton>
      );
    }
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    openWithArrowDown(screen.getByRole("button", { name: "Esfuerzo" }));
    await screen.findByRole("menu");

    const medium = screen.getByRole("menuitemradio", { name: "Medio" });
    expect(medium.getAttribute("aria-checked")).toBe("true");
    expect(medium.querySelector(".mi-check")).not.toBeNull();
    const high = screen.getByRole("menuitemradio", { name: "Alto" });
    expect(high.getAttribute("aria-checked")).toBe("false");
    expect(high.querySelector(".mi-check")).toBeNull();

    fireEvent.click(high);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith("high"));

    openWithArrowDown(screen.getByRole("button", { name: "Esfuerzo" }));
    await screen.findByRole("menu");
    expect(screen.getByRole("menuitemradio", { name: "Alto" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("menuitemradio", { name: "Medio" }).getAttribute("aria-checked")).toBe("false");
  });

  it("los items deshabilitados no se activan", async () => {
    const onAction = vi.fn();
    render(
      <MenuButton trigger={<IconButton icon="dots" label="Mas" />} aria-label="Acciones" onAction={onAction}>
        <MenuItem id="a" label="Bloqueado" isDisabled />
      </MenuButton>,
    );
    openWithArrowDown(screen.getByRole("button", { name: "Mas" }));
    await screen.findByRole("menu");
    const item = screen.getByRole("menuitem", { name: "Bloqueado" });
    expect(item.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(item);
    expect(onAction).not.toHaveBeenCalled();
  });

  it("Menu se compone con MenuTrigger y Button importados solo desde ../ui", async () => {
    const onAction = vi.fn();
    render(
      <MenuTrigger>
        <Button icon="plus">Nuevo</Button>
        <Menu onAction={onAction}>
          <MenuItem id="chat" label="Conversacion" />
        </Menu>
      </MenuTrigger>,
    );
    const trigger = screen.getByRole("button", { name: "Nuevo" });
    expect(trigger.getAttribute("aria-haspopup")).toBe("true");
    openWithArrowDown(trigger);
    const menu = await screen.findByRole("menu");
    // Sin aria-label propio, el menu toma el nombre del disparador.
    expect(menu.getAttribute("aria-labelledby")).toBe(trigger.id);
    fireEvent.click(screen.getByRole("menuitem", { name: "Conversacion" }));
    await waitFor(() => expect(onAction).toHaveBeenCalled());
    expect(onAction.mock.calls[0][0]).toBe("chat");
  });
});
