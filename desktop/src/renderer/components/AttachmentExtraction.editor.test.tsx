import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import { AttachmentExtraction, type AttachmentExtractionEditor } from "./AttachmentExtraction";
import { ExtractionUpdateError } from "./attachmentExtractionRuntime";

afterEach(cleanup);

const artifact = (overrides: Record<string, unknown> = {}) => ({
  phase: "ready", depth: "semantic", extractor: "text", preview: "Texto completo del adjunto\nsegunda linea", warnings: [],
  provenance: { source: "local", mime_type: "text/plain", size_bytes: 40 }, degraded_reason: null, revision: 1, corrected_at: null, ...overrides,
});
const extraction = (art: unknown = artifact(), overrides: Record<string, unknown> = {}) => ({
  status: "extracted", text: "Texto completo del adjunto", display_name: "nota.txt", mime_type: "text/plain", size_bytes: 40, extractor: "text",
  degraded: false, degraded_reason: "", warnings: [], artifact: art, ...overrides,
});
const makeEditor = (save: AttachmentExtractionEditor["save"] = vi.fn(() => Promise.resolve()), reload: (() => void) | null = vi.fn()): AttachmentExtractionEditor => ({ save, ...(reload ? { reload } : {}) });
const editButton = () => screen.getByRole("button", { name: "Editar texto" });
const textarea = () => screen.getByRole("textbox", { name: "Texto corregido del adjunto" }) as HTMLTextAreaElement;
const saveButton = () => screen.getByRole("button", { name: /Guardar corrección|Guardando/ }) as HTMLButtonElement;
const type = (value: string) => fireEvent.change(textarea(), { target: { value } });
const open = () => { fireEvent.click(editButton()); return textarea(); };

describe("AttachmentExtraction: disponibilidad del editor", () => {
  it("sin editor o sin artifact valido no hay boton Editar y el visor sigue igual", () => {
    render(<AttachmentExtraction extraction={extraction()} name="nota.txt" />);
    expect(screen.queryByRole("button", { name: "Editar texto" })).toBeNull();
    expect(screen.getByText("Texto completo del adjunto").tagName).toBe("PRE");
    cleanup();
    render(<AttachmentExtraction extraction={extraction(null)} editor={makeEditor()} />);
    expect(screen.queryByRole("button", { name: "Editar texto" })).toBeNull();
    cleanup();
    render(<AttachmentExtraction extraction={extraction({ ...artifact(), revision: 0 })} editor={makeEditor()} />);
    expect(screen.queryByRole("button", { name: "Editar texto" })).toBeNull();
  });

  it("con editor y artifact muestra la revision y la marca de corregido solo si lo esta", () => {
    render(<AttachmentExtraction extraction={extraction(artifact({ revision: 3, corrected_at: "2026-10-19T12:00:00Z" }))} editor={makeEditor()} />);
    expect(screen.getByText("Revisión 3")).toBeTruthy();
    expect(screen.getByText("Corregido")).toBeTruthy();
    expect(editButton()).toBeTruthy();
    cleanup();
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor()} />);
    expect(screen.queryByText("Corregido")).toBeNull();
  });
});

describe("AttachmentExtraction: edicion y guardado", () => {
  it("al editar carga el texto COMPLETO del artifact (no el acotado), con foco en el campo y ayuda asociada", async () => {
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor()} />);
    const field = open();
    expect(field.value).toBe("Texto completo del adjunto\nsegunda linea");
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(field.getAttribute("aria-invalid")).toBeNull();
    const described = (field.getAttribute("aria-describedby") ?? "").split(" ").map((id) => document.getElementById(id)?.textContent ?? "");
    expect(described[0]).toContain("No puede contener rutas locales");
    expect(described[1]).toBe("40 de 100000 caracteres");
    expect(saveButton().disabled).toBe(true);
  });

  it("guardar envia el borrador y la revision base, bloquea el doble envio y vuelve al visor con foco en Editar", async () => {
    let finish: () => void = () => undefined;
    const save = vi.fn(() => new Promise<void>((resolve) => { finish = resolve; }));
    render(<AttachmentExtraction extraction={extraction(artifact({ revision: 4 }))} editor={makeEditor(save)} />);
    open();
    type("Texto corregido por la persona");
    expect(saveButton().disabled).toBe(false);
    fireEvent.click(saveButton());
    fireEvent.click(saveButton());
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith("Texto corregido por la persona", 4);
    expect(saveButton().textContent).toBe("Guardando…");
    expect(saveButton().disabled).toBe(true);
    expect(textarea().disabled).toBe(true);
    await act(async () => { finish(); });
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Texto corregido del adjunto" })).toBeNull());
    expect(screen.getByRole("status").textContent).toBe("Corrección guardada (revisión 5).");
    await waitFor(() => expect(document.activeElement).toBe(editButton()));
  });

  it("cancelar descarta el borrador sin guardar y devuelve el foco", async () => {
    const save = vi.fn(() => Promise.resolve());
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor(save)} />);
    open();
    type("cambio descartado");
    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(save).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(editButton()));
    expect(open().value).toBe("Texto completo del adjunto\nsegunda linea");
  });

  it("un texto sin cambios no se puede guardar y el vacio si (borrar una extraccion mala)", () => {
    const save = vi.fn(() => Promise.resolve());
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor(save)} />);
    open();
    expect(saveButton().disabled).toBe(true);
    type("");
    expect(saveButton().disabled).toBe(false);
    fireEvent.click(saveButton());
    expect(save).toHaveBeenCalledWith("", 1);
  });

  it("pasar de 100000 caracteres marca el campo invalido y bloquea el guardado", () => {
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor()} />);
    open();
    type("x".repeat(100_001));
    expect(textarea().getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("100001 de 100000 caracteres").className).toContain("bad");
    expect(saveButton().disabled).toBe(true);
    type("x".repeat(100_000));
    expect(saveButton().disabled).toBe(false);
  });
});

describe("AttachmentExtraction: fallos del runtime", () => {
  const fail = async (error: unknown) => {
    const save = vi.fn(() => Promise.reject(error));
    const editor = makeEditor(save);
    render(<AttachmentExtraction extraction={extraction()} editor={editor} />);
    open();
    type("borrador importante");
    await act(async () => { fireEvent.click(saveButton()); });
    return editor;
  };

  it("conflicto: avisa, CONSERVA el borrador, sigue en edicion y ofrece recargar", async () => {
    const editor = await fail(new ExtractionUpdateError("conflict"));
    expect(screen.getByRole("status").textContent).toContain("El texto cambió en otro lugar");
    expect(textarea().value).toBe("borrador importante");
    expect(textarea().disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Recargar extracción" }));
    expect(editor.reload).toHaveBeenCalledTimes(1);
  });

  it("sin reload no se ofrece el boton de recarga", async () => {
    const save = vi.fn(() => Promise.reject(new ExtractionUpdateError("conflict")));
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor(save, null)} />);
    open();
    type("x");
    await act(async () => { fireEvent.click(saveButton()); });
    expect(screen.queryByRole("button", { name: "Recargar extracción" })).toBeNull();
  });

  it.each([
    [new ExtractionUpdateError("rejected", "path"), "El texto contiene una ruta local"],
    [new ExtractionUpdateError("rejected", "secret"), "El texto contiene una credencial sin redactar"],
    [new ExtractionUpdateError("rejected", "url"), "El texto contiene una dirección con usuario"],
    [new ExtractionUpdateError("rejected", "scheme"), "un tipo no permitido"],
    [new ExtractionUpdateError("rejected", "control"), "caracteres de control"],
    [new ExtractionUpdateError("rejected", null), "contenido que no se puede guardar"],
    [new ExtractionUpdateError("not_found"), "El adjunto ya no existe"],
    [new ExtractionUpdateError("unavailable"), "no permite corregir extracciones"],
    [new ExtractionUpdateError("invalid"), "La corrección no es válida"],
    [new ExtractionUpdateError("busy"), "El runtime está ocupado"],
    [new ExtractionUpdateError("timeout"), "No hubo respuesta a tiempo"],
    [new Error("algo raro"), "No se pudo guardar la corrección"],
  ])("fallo %# se explica con un mensaje propio y conserva el borrador", async (error, message) => {
    await fail(error);
    expect(screen.getByRole("status").textContent).toContain(message);
    expect(textarea().value).toBe("borrador importante");
  });

  it("al volver a escribir desaparece el aviso de error", async () => {
    await fail(new ExtractionUpdateError("rejected", "path"));
    type("borrador corregido");
    expect(screen.getByRole("status").textContent).toBe("");
  });

  it("el mensaje de error nunca repite el texto del borrador ni del error", async () => {
    await fail(new Error("password=super-secreto"));
    expect(document.body.textContent).not.toContain("super-secreto");
  });
});

describe("AttachmentExtraction: cambios concurrentes y limites de vista", () => {
  it("si la revision cambia mientras se edita avisa, bloquea guardar y permite rebasar de forma explicita", async () => {
    const save = vi.fn(() => Promise.resolve());
    const editor = makeEditor(save);
    const { rerender } = render(<AttachmentExtraction extraction={extraction(artifact({ revision: 1 }))} editor={editor} />);
    open();
    type("mi borrador");
    rerender(<AttachmentExtraction extraction={extraction(artifact({ revision: 2, preview: "otro cambio" }))} editor={editor} />);
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("revisión 2");
    expect(textarea().value).toBe("mi borrador");
    expect(saveButton().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Usar la revisión actual como base" }));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(saveButton().disabled).toBe(false);
    fireEvent.click(saveButton());
    expect(save).toHaveBeenCalledWith("mi borrador", 2);
  });

  it("si el preview supera el limite de la vista lo dice y el editor sigue teniendo el texto completo", () => {
    const long = "palabra ".repeat(6_000);
    render(<AttachmentExtraction extraction={extraction(artifact({ preview: long }), { text: long })} editor={makeEditor()} />);
    expect(screen.getByText(/Se muestran los primeros 40000 caracteres; el editor contiene el texto completo \(48000\)/)).toBeTruthy();
    expect(open().value).toBe(long);
  });

  it("no muestra la nota de recorte cuando el texto cabe", () => {
    render(<AttachmentExtraction extraction={extraction()} editor={makeEditor()} />);
    expect(screen.queryByText(/Se muestran los primeros/)).toBeNull();
  });
});
