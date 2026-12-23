import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { i18n, setLanguage } from "../i18n";
import { conversation as conversationText } from "../i18n/resources/conversation";
import { ComposerView, type ComposerViewProps } from "./Composer";
import type { PublicCommandDescriptor } from "./experienceTypes";
import { MODEL_BLOCKER_CLOUD_LICENSE, type ModelTarget } from "../../shared/protocol";

const COMMANDS: readonly PublicCommandDescriptor[] = [
  { name: "/status", description: "Estado local", usage: "/status", arguments: [], keywords: [], available: true },
];

const MODELS: readonly ModelTarget[] = [
  { target_id: "model-a", provider: "ollama", model: "qwen", display_name: "Qwen local", origin: "configured", scope: "local", ready: true, capabilities: [] },
  { target_id: "model-b", provider: "openai", model: "gpt", display_name: "GPT nube", origin: "configured", scope: "cloud", ready: true, capabilities: [] },
  { target_id: "model-c", provider: "ollama", model: "x", display_name: "Sin instalar", origin: "configured", scope: "local", ready: false, blocker: "Falta descargar el modelo", capabilities: [] },
];

function props(overrides: Partial<ComposerViewProps> = {}): ComposerViewProps {
  return {
    busy: false,
    turnInFlight: false,
    attachments: [],
    commands: COMMANDS,
    effort: "medium",
    onSend: vi.fn(),
    onCancel: vi.fn(),
    onPickAttachments: vi.fn(),
    onRemoveAttachment: vi.fn(),
    onEffortChange: vi.fn(),
    ...overrides,
  };
}

beforeAll(() => {
  i18n.addResourceBundle("es", "conversation", conversationText.es, true, true);
  i18n.addResourceBundle("en", "conversation", conversationText.en, true, true);
  setLanguage("es");
});
afterEach(() => {
  cleanup();
  setLanguage("es");
});

async function openMenu(name: string | RegExp): Promise<HTMLElement> {
  const trigger = screen.getByRole("button", { name });
  trigger.focus();
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  fireEvent.keyUp(trigger, { key: "ArrowDown" });
  return screen.findByRole("menu");
}

const input = () => screen.getByRole("textbox", { name: "Mensaje para Nexo" }) as HTMLTextAreaElement;

describe("menu + (adjuntar y anadir)", () => {
  it("lista adjuntar con descripcion y atajo; pegar imagen y carpeta solo si hay manejador", async () => {
    const { unmount } = render(<ComposerView {...props()} />);
    const menu = await openMenu("Adjuntar o añadir");
    const attach = screen.getByRole("menuitem", { name: "Adjuntar archivos" });
    expect(attach.querySelector(".mi-d")!.textContent).toBe("Imágenes, documentos y código de este equipo");
    expect(attach.querySelector("kbd.kbd.mi-k")!.textContent).toBe("Ctrl U");
    expect(screen.queryByRole("menuitem", { name: "Pegar imagen del portapapeles" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Añadir carpeta de trabajo" })).toBeNull();
    expect(menu.closest(".pop")).not.toBeNull();
    unmount();

    render(<ComposerView {...props({ onStageClipboardImage: vi.fn(), onAddWorkingDirectory: vi.fn() })} />);
    await openMenu("Adjuntar o añadir");
    expect(screen.getByRole("menuitem", { name: "Pegar imagen del portapapeles" })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "Añadir carpeta de trabajo" }).querySelector(".mi-d")!.textContent)
      .toBe("Da acceso a otra carpeta en esta conversación");
  });

  it("cada item llama a su manejador", async () => {
    const onStageClipboardImage = vi.fn();
    const onAddWorkingDirectory = vi.fn();
    render(<ComposerView {...props({ onStageClipboardImage, onAddWorkingDirectory })} />);

    await openMenu("Adjuntar o añadir");
    fireEvent.click(screen.getByRole("menuitem", { name: "Pegar imagen del portapapeles" }));
    await waitFor(() => expect(onStageClipboardImage).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());

    await openMenu("Adjuntar o añadir");
    fireEvent.click(screen.getByRole("menuitem", { name: "Añadir carpeta de trabajo" }));
    await waitFor(() => expect(onAddWorkingDirectory).toHaveBeenCalledTimes(1));
  });

  it("un rechazo al anadir carpeta muestra un mensaje seguro", async () => {
    const onAddWorkingDirectory = vi.fn().mockRejectedValue(new Error("C:\\secreto"));
    render(<ComposerView {...props({ onAddWorkingDirectory })} />);
    await openMenu("Adjuntar o añadir");
    fireEvent.click(screen.getByRole("menuitem", { name: "Añadir carpeta de trabajo" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("No se pudo añadir la carpeta de trabajo."));
    expect(document.body.textContent).not.toContain("secreto");
  });

  it("Ctrl+U abre el selector desde el cuadro y se desactiva con busy o sin ingestion", () => {
    const onPickAttachments = vi.fn();
    const { rerender } = render(<ComposerView {...props({ onPickAttachments })} />);
    expect(fireEvent.keyDown(input(), { key: "u", ctrlKey: true })).toBe(false);
    expect(onPickAttachments).toHaveBeenCalledTimes(1);

    rerender(<ComposerView {...props({ onPickAttachments, attachmentInputEnabled: false })} />);
    fireEvent.keyDown(input(), { key: "u", ctrlKey: true });
    expect(onPickAttachments).toHaveBeenCalledTimes(1);
  });

  it("el boton + queda deshabilitado con busy y los items sin ingestion", async () => {
    const { rerender } = render(<ComposerView {...props({ busy: true })} />);
    expect((screen.getByRole("button", { name: "Adjuntar o añadir" }) as HTMLButtonElement).disabled).toBe(true);

    rerender(<ComposerView {...props({ attachmentInputEnabled: false })} />);
    await openMenu("Adjuntar o añadir");
    expect(screen.getByRole("menuitem", { name: "Adjuntar archivos" }).getAttribute("aria-disabled")).toBe("true");
  });
});

describe("menu de permisos", () => {
  it("muestra los tres modos con descripcion y solo se pinta con modo y manejador", async () => {
    const { rerender } = render(<ComposerView {...props({ permissionMode: "accept_edits", onPermissionModeChange: vi.fn() })} />);
    await openMenu("Permisos: Aceptar ediciones");
    const items = screen.getAllByRole("menuitemradio");
    expect(items.map((item) => item.querySelector(".mi-l")!.textContent)).toEqual(["Preguntar antes", "Aceptar ediciones", "Automático"]);
    // Las descripciones reflejan PermissionModePolicy (nexo/permission_policy.py): Automatico no excluye nada.
    expect(items[0]!.querySelector(".mi-d")!.textContent).toBe("Pide aprobación antes de editar, ejecutar o enviar a la nube");
    expect(items[1]!.querySelector(".mi-d")!.textContent).toBe("Edita en las carpetas de trabajo sin preguntar; comandos, borrados, sobrescrituras y envíos a la nube piden aprobación");
    expect(items[2]!.querySelector(".mi-d")!.textContent).toBe("Omite aprobaciones ordinarias y el sandbox interno; pide confirmación al activarlo");
    expect(items[1]!.getAttribute("aria-checked")).toBe("true");
    expect(items[1]!.querySelector(".mi-check")).not.toBeNull();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());

    rerender(<ComposerView {...props({ permissionMode: "ask" })} />);
    expect(screen.queryByRole("button", { name: /^Permisos/ })).toBeNull();
  });

  it("elegir con teclado (flechas + Enter) notifica el modo", async () => {
    const onPermissionModeChange = vi.fn();
    render(<ComposerView {...props({ permissionMode: "ask", onPermissionModeChange })} />);
    await openMenu("Permisos: Preguntar antes");
    await waitFor(() => expect(document.activeElement?.closest("[role=menu]")).not.toBeNull());
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    fireEvent.keyDown(document.activeElement!, { key: "Enter" });
    fireEvent.keyUp(document.activeElement!, { key: "Enter" });
    await waitFor(() => expect(onPermissionModeChange).toHaveBeenCalledWith("accept_edits"));
  });
});

describe("menu de modo de trabajo", () => {
  it("solo promete bloqueo cuando se negocia mission_mode_limits", async () => {
    const { unmount } = render(<ComposerView {...props({ missionModeEnforced: true, onMissionModeChange: vi.fn() })} />);
    await openMenu("Modo de trabajo: Automático");
    expect(screen.getByRole("menuitemradio", { name: "Planificar" }).querySelector(".mi-d")!.textContent)
      .toBe("Propone un plan; el backend bloquea cambios, comandos y tests durante este turno");
    unmount();
    render(<ComposerView {...props({ onMissionModeChange: vi.fn() })} />);
    await openMenu("Modo de trabajo: Automático");
    expect(screen.getByRole("menuitemradio", { name: "Planificar" }).querySelector(".mi-d")!.textContent)
      .toContain("aún no bloquea escrituras");
  });
  it("presenta el presupuesto observado como estimacion y no inventa un porcentaje ausente", () => {
    const { rerender } = render(<ComposerView {...props({ contextUsedTokens: 20, contextLimitTokens: 100 })} />);
    expect(screen.getByRole("meter", { name: "Entrada estimada: 20 de 100 tokens (20 %)" }).getAttribute("aria-valuenow")).toBe("20");
    rerender(<ComposerView {...props({ contextUsedTokens: null, contextLimitTokens: null })} />);
    expect(screen.queryByRole("meter")).toBeNull();
  });
  it("habilita los seis modos negociados y envia la seleccion tipada", async () => {
    const onMissionModeChange = vi.fn();
    render(<ComposerView {...props({ missionMode: "REVIEW", onMissionModeChange })} />);
    const menu = await openMenu("Modo de trabajo: Revisar");
    expect(menu.querySelector(".mhead-note")).toBeNull();
    for (const item of screen.getAllByRole("menuitemradio")) expect(item.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Construir" }));
    await waitFor(() => expect(onMissionModeChange).toHaveBeenCalledWith("BUILD"));
  });
  it("solo Automatico esta habilitado y seleccionado; avisa de que el runtime no admite elegir", async () => {
    render(<ComposerView {...props()} />);
    const menu = await openMenu("Modo de trabajo: Automático");
    expect(menu.querySelector(".mhead-note")!.textContent).toBe("El runtime todavía no admite elegir el modo");
    const items = screen.getAllByRole("menuitemradio");
    expect(items.map((item) => item.querySelector(".mi-l")!.textContent)).toEqual([
      "Automático", "Explorar", "Planificar", "Construir", "Revisar", "Depurar", "Autónomo",
    ]);
    for (const item of items) expect(item.querySelector(".mi-d")!.textContent).toBeTruthy();
    const [auto, ...rest] = items;
    expect(auto!.getAttribute("aria-checked")).toBe("true");
    expect(auto!.getAttribute("aria-disabled")).toBeNull();
    for (const item of rest) {
      expect(item.getAttribute("aria-disabled")).toBe("true");
      expect(item.getAttribute("aria-checked")).toBe("false");
    }
  });

  it("pulsar un modo deshabilitado no cambia nada", async () => {
    render(<ComposerView {...props()} />);
    await openMenu("Modo de trabajo: Automático");
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Planificar" }));
    expect(screen.getByRole("menuitemradio", { name: "Planificar" }).getAttribute("aria-checked")).toBe("false");
    expect(screen.getByRole("menuitemradio", { name: "Automático" }).getAttribute("aria-checked")).toBe("true");
    // El menu sigue abierto y el chip (oculto tras el popover) conserva su etiqueta.
    expect(screen.getByRole("button", { name: "Modo de trabajo: Automático", hidden: true })).toBeTruthy();
  });
});

describe("menu de modelo y esfuerzo", () => {
  it("el chip resume modelo y esfuerzo y el menu tiene secciones Modelo y Esfuerzo", async () => {
    render(<ComposerView {...props({ modelId: "model-a", models: MODELS, onModelChange: vi.fn(), effort: "high" })} />);
    const chip = screen.getByRole("button", { name: "Modelo y esfuerzo: Qwen local · Alto" });
    expect(chip.textContent).toContain("Qwen local");
    expect(chip.textContent).toContain("· Alto");

    const menu = await openMenu("Modelo y esfuerzo: Qwen local · Alto");
    expect(Array.from(menu.querySelectorAll(".mhead")).map((node) => node.firstChild!.textContent)).toEqual(["Modelo", "Esfuerzo"]);
    expect(menu.querySelector(".mhead-note")!.textContent).toBe("Se aplica al siguiente turno de esta conversación.");

    const qwen = screen.getByRole("menuitemradio", { name: "Qwen local" });
    expect(qwen.getAttribute("aria-checked")).toBe("true");
    expect(qwen.querySelector(".mi-d")!.textContent).toBe("ollama · local");
    expect(screen.getByRole("menuitemradio", { name: "GPT nube" }).querySelector(".mi-d")!.textContent).toBe("openai · nube");
    const blocked = screen.getByRole("menuitemradio", { name: "Sin instalar" });
    expect(blocked.getAttribute("aria-disabled")).toBe("true");
    expect(blocked.querySelector(".mi-d")!.textContent).toBe("Falta descargar el modelo");
    expect(screen.getByRole("menuitemradio", { name: "Auto" })).toBeTruthy();

    const efforts = ["Ninguno", "Bajo", "Medio", "Alto", "Máximo"];
    for (const name of efforts) expect(screen.getByRole("menuitemradio", { name })).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: "Alto" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("menuitemradio", { name: "Medio" }).getAttribute("aria-checked")).toBe("false");
  });

  it("elegir modelo y esfuerzo conserva la semantica de onModelChange y onEffortChange", async () => {
    const onModelChange = vi.fn();
    const onEffortChange = vi.fn();
    render(<ComposerView {...props({ modelId: "model-a", models: MODELS, onModelChange, onEffortChange })} />);

    await openMenu(/^Modelo y esfuerzo/);
    fireEvent.click(screen.getByRole("menuitemradio", { name: "GPT nube" }));
    await waitFor(() => expect(onModelChange).toHaveBeenCalledWith("model-b"));
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());

    await openMenu(/^Modelo y esfuerzo/);
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Máximo" }));
    await waitFor(() => expect(onEffortChange).toHaveBeenCalledWith("xhigh"));
    expect(onModelChange).toHaveBeenCalledTimes(1);
    expect(onEffortChange).toHaveBeenCalledTimes(1);
  });

  it("un target cloud sin licencia sale deshabilitado con su explicacion es/en", async () => {
    const onModelChange = vi.fn();
    const locked: ModelTarget = { ...MODELS[1], blocker: MODEL_BLOCKER_CLOUD_LICENSE, ready: false };
    render(<ComposerView {...props({ modelId: "model-a", models: [MODELS[0], locked], onModelChange })} />);
    await openMenu(/^Modelo y esfuerzo/);
    const item = screen.getByRole("menuitemradio", { name: /GPT nube/ });
    expect(item.getAttribute("aria-disabled")).toBe("true");
    expect(item.textContent).toContain("No disponible por licencia");
    expect(item.textContent).not.toContain(MODEL_BLOCKER_CLOUD_LICENSE);
    fireEvent.click(item);
    expect(onModelChange).not.toHaveBeenCalled();
  });

  it("elegir Auto envia el id auto; un modelo no listo no se puede elegir", async () => {
    const onModelChange = vi.fn();
    render(<ComposerView {...props({ modelId: "model-a", models: MODELS, onModelChange })} />);
    await openMenu(/^Modelo y esfuerzo/);
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Sin instalar" }));
    expect(onModelChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Auto" }));
    await waitFor(() => expect(onModelChange).toHaveBeenCalledWith("auto"));
  });

  it("sin modelo solo hay seccion de esfuerzo; con busy o sin conversacion el esfuerzo queda deshabilitado", async () => {
    const { rerender } = render(<ComposerView {...props({ effort: "fuera-de-rango" })} />);
    const menu = await openMenu("Modelo y esfuerzo: Esfuerzo · Medio");
    expect(Array.from(menu.querySelectorAll(".mhead")).map((node) => node.firstChild!.textContent)).toEqual(["Esfuerzo"]);
    expect(screen.getByRole("menuitemradio", { name: "Medio" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());

    rerender(<ComposerView {...props({ effortEnabled: false })} />);
    await openMenu(/^Modelo y esfuerzo/);
    expect(screen.getByRole("menuitemradio", { name: "Alto" }).getAttribute("aria-disabled")).toBe("true");
  });

  it("refleja el modelo y esfuerzo de otra conversacion al re-renderizar", () => {
    const { rerender } = render(<ComposerView {...props({ modelId: "model-a", models: MODELS, onModelChange: vi.fn(), effort: "low" })} />);
    expect(screen.getByRole("button", { name: "Modelo y esfuerzo: Qwen local · Bajo" })).toBeTruthy();
    rerender(<ComposerView {...props({ modelId: "auto", models: MODELS, onModelChange: vi.fn(), effort: "xhigh" })} />);
    expect(screen.getByRole("button", { name: "Modelo y esfuerzo: Auto · Máximo" })).toBeTruthy();
  });
});

describe("variantes, envio y popovers", () => {
  it("conversation: 2 filas, placeholder de respuesta, sugerencias y pista", () => {
    render(<ComposerView {...props()} />);
    expect(input().rows).toBe(2);
    expect(input().placeholder).toBe("Responde o pide otro cambio…");
    expect(screen.getByRole("group", { name: "Sugerencias iniciales" })).toBeTruthy();
    expect(screen.getByText("/ comandos · @ archivos").className).toContain("meta");
  });

  it("home: 3 filas, placeholder de inicio, topChips y sin sugerencias", () => {
    render(<ComposerView {...props({ variant: "home", topChips: <button type="button">Nexo</button> })} />);
    expect(input().rows).toBe(3);
    expect(input().placeholder).toBe("Pide un cambio o haz una pregunta…");
    expect(screen.queryByRole("group", { name: "Sugerencias iniciales" })).toBeNull();
    const chip = screen.getByRole("button", { name: "Nexo" });
    expect(chip.closest(".cmp-top")).not.toBeNull();
    expect(chip.closest(".cmp")).not.toBeNull();
  });

  it("sin topChips no se pinta la fila superior", () => {
    const { container } = render(<ComposerView {...props({ variant: "home" })} />);
    expect(container.querySelector(".cmp-top")).toBeNull();
  });

  it("Enter envia, Shift+Enter no, e IME en composicion no envia", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    fireEvent.change(input(), { target: { value: "hola" } });
    fireEvent.keyDown(input(), { key: "Enter", shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(input(), { key: "Enter", keyCode: 229 });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(input(), { key: "Enter", isComposing: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("hola", []);
    expect(input().value).toBe("");
  });

  it("con turno en curso el boton de enviar se sustituye por Detener y cancela el turno", () => {
    const onCancel = vi.fn();
    render(<ComposerView {...props({ busy: true, turnInFlight: true, onCancel })} />);
    expect(screen.queryByRole("button", { name: "Enviar (Enter)" })).toBeNull();
    const stop = screen.getByRole("button", { name: "Detener" });
    expect(stop.className).toContain("send");
    fireEvent.click(stop);
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("busy deshabilita el cuadro y cambia el placeholder", () => {
    render(<ComposerView {...props({ busy: true })} />);
    expect(input().disabled).toBe(true);
    expect(input().placeholder).toBe("Nexo está trabajando…");
    expect((screen.getByRole("button", { name: "Enviar (Enter)" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("la paleta y las menciones son popovers .pop anclados al cuadro, fuera de .cmp", () => {
    const { container } = render(<ComposerView {...props({ fileSuggestions: ["src/a.ts"] })} />);
    fireEvent.change(input(), { target: { value: "/" } });
    const palette = screen.getByRole("listbox", { name: "Comandos de Nexo" });
    expect(palette.closest(".pop")).not.toBeNull();
    expect(palette.closest(".cmp")).toBeNull();
    expect(palette.closest(".cmp-anchor")).toBe(container.querySelector(".cmp-anchor"));
    const mentions = screen.getByRole("list", { name: "Archivos encontrados" });
    expect(mentions.className).toContain("pop");
    expect(mentions.closest(".cmp")).toBeNull();
  });

  it("las menciones @ buscan con debounce", async () => {
    const onSearchFileMentions = vi.fn();
    render(<ComposerView {...props({ onSearchFileMentions })} />);
    fireEvent.change(input(), { target: { value: "revisa @arc" } });
    expect(onSearchFileMentions).not.toHaveBeenCalledWith("arc");
    await waitFor(() => expect(onSearchFileMentions).toHaveBeenCalledWith("arc"), { timeout: 1500 });
  });

  it("los textos salen en ingles al cambiar el idioma", async () => {
    setLanguage("en");
    render(<ComposerView {...props({ permissionMode: "ask", onPermissionModeChange: vi.fn() })} />);
    expect(screen.getByRole("textbox", { name: "Message for Nexo" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Message composer" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Send (Enter)" })).toBeTruthy();
    expect(screen.getByText("/ commands · @ files")).toBeTruthy();
    await openMenu("Permissions: Ask first");
    expect(screen.getByRole("menuitemradio", { name: "Accept edits" })).toBeTruthy();
  });
});
