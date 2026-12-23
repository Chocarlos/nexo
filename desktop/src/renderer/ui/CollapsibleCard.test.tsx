import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { ActivityMark, Callout, CollapsibleCard, Pill } from "./index";

beforeAll(() => setLanguage("es"));
afterEach(cleanup);

describe("CollapsibleCard", () => {
  it("nace plegada: el encabezado se ve y el contenido queda fuera del arbol de accesibilidad", () => {
    render(
      <CollapsibleCard title="Licencia" summary="Importa o retira el documento." icon="badge" status={<Pill tone="ok">free</Pill>}>
        <button type="button">Importar</button>
      </CollapsibleCard>,
    );
    const trigger = screen.getByRole("button", { name: "Licencia" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Importa o retira el documento.")).toBeTruthy();
    expect(screen.getByText("free").className).toBe("pill ok");
    expect(screen.queryByRole("button", { name: "Importar" })).toBeNull();
    // Sigue montado: plegar no destruye a los hijos.
    expect(screen.getByText("Importar")).toBeTruthy();
    expect(trigger.closest(".card")?.getAttribute("data-expanded")).toBeNull();
  });

  it("se abre y se cierra con el boton del encabezado", () => {
    render(<CollapsibleCard title="Canal" summary="Resumen"><button type="button">Buscar</button></CollapsibleCard>);
    const trigger = screen.getByRole("button", { name: "Canal" });
    fireEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("button", { name: "Buscar" })).toBeTruthy();
    expect(trigger.closest(".card")?.getAttribute("data-expanded")).toBe("true");
    fireEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: "Buscar" })).toBeNull();
  });

  it("el id se queda en la raiz: sirve para enlazar la tarjeta o llevar el scroll hasta ella", () => {
    render(<CollapsibleCard id="dg-license" title="Licencia"><p>Cuerpo</p></CollapsibleCard>);
    const root = document.getElementById("dg-license");
    expect(root?.classList.contains("ui-cc")).toBe(true);
    expect(root?.contains(screen.getByRole("button", { name: "Licencia" }))).toBe(true);
  });

  it("el boton se llama como el titulo, se describe con el resumen y controla un grupo con ese mismo nombre", () => {
    render(<CollapsibleCard title="Actualizaciones locales" summary="Verifica sin red." status={<Pill>2 paquetes</Pill>} defaultExpanded><p>Cuerpo</p></CollapsibleCard>);
    const trigger = screen.getByRole("button", { name: "Actualizaciones locales" });
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(trigger.getAttribute("aria-describedby")).toBeTruthy();
    expect(document.getElementById(trigger.getAttribute("aria-describedby")!)?.textContent).toBe("Verifica sin red.");
    const group = screen.getByRole("group", { name: "Actualizaciones locales" });
    expect(group.id).toBe(trigger.getAttribute("aria-controls"));
    expect(within(group).getByText("Cuerpo")).toBeTruthy();
    // El titulo es un encabezado de nivel 3 que contiene al boton.
    expect(screen.getByRole("heading", { level: 3 }).contains(trigger)).toBe(true);
  });

  it("conserva lo escrito en sus hijos al plegarla y abrirla", () => {
    render(<CollapsibleCard title="Licencia" defaultExpanded><textarea aria-label="Documento" defaultValue="" /></CollapsibleCard>);
    fireEvent.change(screen.getByRole("textbox", { name: "Documento" }), { target: { value: "borrador" } });
    fireEvent.click(screen.getByRole("button", { name: "Licencia" }));
    expect(screen.queryByRole("textbox", { name: "Documento" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Licencia" }));
    expect((screen.getByRole("textbox", { name: "Documento" }) as HTMLTextAreaElement).value).toBe("borrador");
  });

  it("modo controlado: avisa del cambio y deja que el padre decida", () => {
    const changed = vi.fn();
    function Host() {
      const [open, setOpen] = useState(false);
      return <CollapsibleCard title="Controlada" isExpanded={open} onExpandedChange={(next) => { changed(next); setOpen(next); }}><p>Dentro</p></CollapsibleCard>;
    }
    render(<Host />);
    const trigger = screen.getByRole("button", { name: "Controlada" });
    fireEvent.click(trigger);
    expect(changed).toHaveBeenLastCalledWith(true);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(trigger);
    expect(changed).toHaveBeenLastCalledWith(false);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    cleanup();
    // Sin que el padre cambie `isExpanded`, la tarjeta no se mueve sola.
    render(<CollapsibleCard title="Fija" isExpanded={false} onExpandedChange={changed}><p>Dentro</p></CollapsibleCard>);
    fireEvent.click(screen.getByRole("button", { name: "Fija" }));
    expect(screen.getByRole("button", { name: "Fija" }).getAttribute("aria-expanded")).toBe("false");
  });

  it("los ids de varias tarjetas no chocan", () => {
    render(<><CollapsibleCard title="Una" defaultExpanded><p>1</p></CollapsibleCard><CollapsibleCard title="Otra" defaultExpanded><p>2</p></CollapsibleCard></>);
    const ids = [...document.querySelectorAll("[id]")].map((element) => element.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(screen.getByRole("group", { name: "Una" })).not.toBe(screen.getByRole("group", { name: "Otra" }));
  });
});

describe("Callout", () => {
  it("es una nota con icono decorativo y aplica el tono", () => {
    const { container, rerender } = render(<Callout title="Aviso">Texto</Callout>);
    const note = screen.getByRole("note");
    expect(note.className).toBe("ui-callout");
    expect(within(note).getByText("Aviso").className).toBe("ui-callout__title");
    expect(container.querySelector(".ui-callout__icon")?.getAttribute("aria-hidden")).toBe("true");
    expect(container.querySelector("svg.ic")).not.toBeNull();
    rerender(<Callout tone="bad" icon="alert" role="alert">Falló</Callout>);
    expect(screen.getByRole("alert").className).toBe("ui-callout bad");
    rerender(<Callout tone="ok" icon="check" role="status">Hecho</Callout>);
    expect(screen.getByRole("status").className).toBe("ui-callout ok");
  });

  it("acepta un elemento propio como icono, p. ej. la marca animada de actividad", () => {
    const { container } = render(<Callout tone="accent" icon={<ActivityMark />} role="status">Trabajando…</Callout>);
    expect(container.querySelector(".ui-callout__icon svg.nl")).not.toBeNull();
    expect(screen.getByRole("status").textContent).toBe("Trabajando…");
  });
});
