import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { i18n, setLanguage } from "../i18n";
import { conversation as conversationText } from "../i18n/resources/conversation";
import { Composer, ComposerView, type ComposerViewProps } from "./Composer";
import { MAX_ATTACHMENT_IDS, type AttachmentViewModel, type PublicCommandDescriptor } from "./experienceTypes";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";

const COMMANDS: readonly PublicCommandDescriptor[] = [
  { name: "/status", description: "Estado local", usage: "/status", arguments: [], keywords: ["salud"], available: true },
  { name: "/job", description: "Detalle de mision", usage: "/job <id>", arguments: ["id"], keywords: ["mision"], available: true },
];

const ATTACHMENT: AttachmentViewModel = {
  id: "att-1",
  name: "captura.png",
  kind: "image",
  extractionStatus: "extracted",
};

function props(overrides: Partial<ComposerViewProps> = {}): ComposerViewProps {
  return {
    busy: false,
    turnInFlight: false,
    attachments: [],
    commands: COMMANDS,
    effort: "none",
    onSend: vi.fn(),
    onCancel: vi.fn(),
    onPickAttachments: vi.fn(),
    onStageDroppedFiles: vi.fn(),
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

const SEND = "Enviar (Enter)";

it.each(["src/my file.py", "src/$&.py", 'src/a"b.py', "src/área.py"])(
  "inserta la mención citada %s sin enviar y conserva el texto al enviarlo",
  (path) => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend, fileSuggestions: [path] })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "Explica @src" } });
    fireEvent.click(screen.getByRole("button", { name: path }));
    expect((input as HTMLTextAreaElement).value).toBe(`Explica @${JSON.stringify(path)} `);
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend).toHaveBeenCalledWith(`Explica @${JSON.stringify(path)}`, []);
  },
);

async function openMenu(name: string | RegExp): Promise<HTMLElement> {
  const trigger = screen.getByRole("button", { name });
  trigger.focus();
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  fireEvent.keyUp(trigger, { key: "ArrowDown" });
  return screen.findByRole("menu");
}

describe("ComposerView", () => {
  it("conecta la peticion de extraccion y solo muestra resultados de adjuntos presentes", () => {
    const onRequestExtraction = vi.fn();
    const { rerender } = render(<ComposerView {...props({ attachments: [ATTACHMENT], onRequestExtraction })} />);
    fireEvent.click(screen.getByRole("button", { name: "Extraer texto de captura.png" }));
    expect(onRequestExtraction).toHaveBeenCalledWith("att-1");
    expect(screen.queryByRole("region", { name: "Texto extraído del adjunto" })).toBeNull();
    const attachmentExtractions = {
      "att-1": { status: "truncated", text: "Texto [REDACTED]", degraded: true, degraded_reason: "Texto parcial", warnings: ["Página incompleta"] },
      missing: { text: "Resultado ajeno" },
    };
    rerender(<ComposerView {...props({ attachments: [ATTACHMENT], attachmentExtractions, onRequestExtraction })} />);
    expect(screen.getByRole("region", { name: "Texto extraído del adjunto" })).toBeTruthy();
    expect(screen.getByText("Texto [REDACTED]")).toBeTruthy();
    expect(screen.getByText("Texto parcial")).toBeTruthy();
    expect(screen.getByText("Página incompleta")).toBeTruthy();
    expect(screen.queryByText("Resultado ajeno")).toBeNull();
    rerender(<ComposerView {...props({ attachments: [], attachmentExtractions, onRequestExtraction })} />);
    expect(screen.queryByText("Texto [REDACTED]")).toBeNull();
  });

  it("inserta con teclado sin ejecutar y soporta Home/End/Escape/Tab", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "/" } });
    expect(screen.getByRole("listbox", { name: "Comandos de Nexo" })).toBeTruthy();
    fireEvent.keyDown(input, { key: "End" });
    fireEvent.keyDown(input, { key: "Tab" });
    expect((input as HTMLTextAreaElement).value).toBe("/job ");
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "/" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox", { name: "Comandos de Nexo" })).toBeNull();
  });

  it("sin comandos disponibles la lista y el anuncio dicen lo mismo", () => {
    const unavailable = COMMANDS.slice(0, 1).map((command) => ({ ...command, available: false }));
    render(<ComposerView {...props({ commands: unavailable })} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Mensaje para Nexo" }), { target: { value: "/" } });
    expect(screen.getByRole("listbox", { name: "Comandos de Nexo" }).textContent).toBe("No hay comandos disponibles");
    expect(screen.getByText("No hay comandos disponibles. Esc para cerrar.")).toBeTruthy();
  });

  it("Escape cierra la paleta aunque el filtro no tenga resultados", () => {
    render(<ComposerView {...props()} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "/sin-coincidencia" } });
    expect(screen.getByRole("listbox", { name: "Comandos de Nexo" })).toBeTruthy();
    expect(screen.getByRole("listbox", { name: "Comandos de Nexo" }).textContent).toBe("Ningún comando coincide");
    expect(screen.getByText("Ningún comando coincide. Esc para cerrar.")).toBeTruthy();

    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox", { name: "Comandos de Nexo" })).toBeNull();
  });

  it("mantiene visible la opcion activa al navegar la paleta", async () => {
    const scrollIntoView = vi.fn();
    const original = HTMLElement.prototype.scrollIntoView;
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scrollIntoView });
    try {
      render(<ComposerView {...props()} />);
      const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
      fireEvent.change(input, { target: { value: "/" } });
      fireEvent.keyDown(input, { key: "ArrowDown" });
      await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({ block: "nearest" }));
      expect(input.getAttribute("aria-activedescendant")).toContain("option-1");
    } finally {
      if (original) {
        Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: original });
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
      }
    }
  });

  it("navega con flechas y Enter inserta la opcion activa", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "/" } });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowUp" });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect((input as HTMLTextAreaElement).value).toBe("/job ");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("el click inserta, restaura foco y no envia", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "/sta" } });
    fireEvent.click(screen.getByRole("option", { name: /status/i }));
    expect((input as HTMLTextAreaElement).value).toBe("/status");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("las sugerencias rellenan y enfocan sin enviar", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    fireEvent.click(screen.getByRole("button", { name: /Audita el runtime/i }));
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" }) as HTMLTextAreaElement;
    expect(input.value).toContain("Audita el runtime");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("envia attachment-only mediante IDs", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ attachments: [ATTACHMENT], onSend })} />);
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend).toHaveBeenCalledWith("", ["att-1"]);
  });

  it.each(["/status", " /JOB job-123 "])("ejecuta el comando %s sin reenviar los adjuntos seleccionados", (command) => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ attachments: [ATTACHMENT], onSend })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: command } });
    expect(screen.getByText("Los adjuntos se conservan para el siguiente mensaje.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend).toHaveBeenLastCalledWith(command.trim(), []);
    fireEvent.change(input, { target: { value: "Resume la imagen" } });
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend).toHaveBeenLastCalledWith("Resume la imagen", ["att-1"]);
  });

  it("no interpreta comandos desconocidos en lugar del contexto adjunto", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ attachments: [ATTACHMENT], onSend })} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Mensaje para Nexo" }), { target: { value: "/desconocido" } });
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend).toHaveBeenCalledWith("/desconocido", ["att-1"]);
  });

  it("bloquea el envio completamente vacio", () => {
    const onSend = vi.fn();
    render(<ComposerView {...props({ onSend })} />);
    const send = screen.getByRole("button", { name: SEND }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.click(send);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("muestra sugerencias solo para conversacion inicial e inactiva", () => {
    const { rerender } = render(<ComposerView {...props({ showInitialSuggestions: false })} />);
    expect(screen.queryByRole("button", { name: /Audita el runtime/i })).toBeNull();
    rerender(<ComposerView {...props({ showInitialSuggestions: true, busy: true })} />);
    expect(screen.queryByRole("button", { name: /Audita el runtime/i })).toBeNull();
  });

  it("el menu de permisos es controlado: marca el modo actual y notifica el elegido", async () => {
    const onPermissionModeChange = vi.fn();
    render(<ComposerView {...props({ permissionMode: "ask", onPermissionModeChange })} />);
    await openMenu("Permisos: Preguntar antes");
    expect(screen.getByRole("menuitemradio", { name: "Preguntar antes" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("menuitemradio", { name: "Automático" }).getAttribute("aria-checked")).toBe("false");
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Automático" }));
    await waitFor(() => expect(onPermissionModeChange).toHaveBeenCalledWith("automatic"));
    expect(onPermissionModeChange).toHaveBeenCalledTimes(1);
  });

  it("expone sugerencias de archivo como botones alcanzables por teclado", () => {
    const onSearchFileMentions = vi.fn();
    render(
      <ComposerView
        {...props({ fileSuggestions: ["src/archivo.ts"], onSearchFileMentions })}
      />,
    );
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.change(input, { target: { value: "@arch" } });
    const suggestion = screen.getByRole("button", { name: "src/archivo.ts" }) as HTMLButtonElement;
    expect(screen.queryByRole("listbox", { name: "Archivos encontrados" })).toBeNull();
    expect(suggestion.tabIndex).toBe(0);
    suggestion.focus();
    expect(document.activeElement).toBe(suggestion);
    fireEvent.click(suggestion);
    expect((input as HTMLTextAreaElement).value).toBe('@"src/archivo.ts" ');
    expect(onSearchFileMentions).toHaveBeenCalledWith("");
  });

  it("drop y paste entregan File sin leer File.path", () => {
    const onStageDroppedFiles = vi.fn();
    const onStageClipboardImage = vi.fn();
    render(<ComposerView {...props({ onStageDroppedFiles, onStageClipboardImage })} />);
    const file = new File(["contenido"], "nota.txt", { type: "text/plain" });
    Object.defineProperty(file, "path", { get: () => { throw new Error("File.path no debe leerse"); } });
    const composer = screen.getByRole("region", { name: "Compositor de mensaje" });
    fireEvent.drop(composer, { dataTransfer: { types: ["Files"], files: [file] } });
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    fireEvent.paste(input, { clipboardData: { files: [file] } });
    expect(onStageDroppedFiles).toHaveBeenNthCalledWith(1, [file]);
    expect(onStageDroppedFiles).toHaveBeenNthCalledWith(2, [file]);
    expect(onStageClipboardImage).not.toHaveBeenCalled();
  });

  it("delega el picker al staging persistente desde el menu +", async () => {
    const onPickAttachments = vi.fn().mockResolvedValue(undefined);
    render(<ComposerView {...props({ onPickAttachments })} />);
    await openMenu("Adjuntar o añadir");
    fireEvent.click(screen.getByRole("menuitem", { name: "Adjuntar archivos" }));
    await waitFor(() => expect(onPickAttachments).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  });

  it("captura rechazos de drop y picker como feedback seguro", async () => {
    const onStageDroppedFiles = vi.fn().mockRejectedValue(new Error("C:\\secreto\\token.txt"));
    const onPickAttachments = vi.fn().mockRejectedValue(new Error("api-key-no-visible"));
    render(<ComposerView {...props({ onStageDroppedFiles, onPickAttachments })} />);
    const file = new File(["contenido"], "nota.txt", { type: "text/plain" });

    fireEvent.drop(screen.getByRole("region", { name: "Compositor de mensaje" }), {
      dataTransfer: { types: ["Files"], files: [file] },
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("No se pudieron adjuntar los archivos."));
    expect(document.body.textContent).not.toContain("C:\\secreto");

    await openMenu("Adjuntar o añadir");
    fireEvent.click(screen.getByRole("menuitem", { name: "Adjuntar archivos" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("No se pudo abrir el selector de archivos."));
    expect(document.body.textContent).not.toContain("api-key-no-visible");
  });

  it("delega una imagen nativa sin File y no la inserta como texto", () => {
    const onStageClipboardImage = vi.fn();
    render(<ComposerView {...props({ onStageClipboardImage })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" }) as HTMLTextAreaElement;
    const notPrevented = fireEvent.paste(input, {
      clipboardData: { files: [], types: ["image/png"], items: [{ type: "image/png" }] },
    });
    expect(notPrevented).toBe(false);
    expect(onStageClipboardImage).toHaveBeenCalledTimes(1);
    expect(input.value).toBe("");
  });

  it("preserva el paste de texto y muestra errores del portapapeles nativo", async () => {
    const onStageClipboardImage = vi.fn().mockRejectedValue(new Error("clipboard unavailable"));
    render(<ComposerView {...props({ onStageClipboardImage })} />);
    const input = screen.getByRole("textbox", { name: "Mensaje para Nexo" });
    const textNotPrevented = fireEvent.paste(input, {
      clipboardData: { files: [], types: ["text/plain"], items: [{ type: "text/plain" }] },
    });
    expect(textNotPrevented).toBe(true);
    expect(onStageClipboardImage).not.toHaveBeenCalled();

    fireEvent.paste(input, {
      clipboardData: { files: [], types: ["image/png"], items: [{ type: "image/png" }] },
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("portapapeles"));
  });

  it("muestra staging y cancela la operacion exacta aun durante un turno", () => {
    const onCancel = vi.fn();
    const onCancelAttachmentOperation = vi.fn();
    render(
      <ComposerView
        {...props({
          busy: true,
          turnInFlight: true,
          onCancel,
          onCancelAttachmentOperation,
          attachmentOperations: [{
            operationId: "op-stage-7",
            itemLabel: "captura.png",
            progress: 140,
            status: "running",
            statusMessage: "Copiando",
          }],
        })}
      />,
    );
    expect(screen.getByText(/En progreso · Copiando/)).toBeTruthy();
    expect(screen.getByText("100%")).toBeTruthy();
    expect((screen.getByRole("progressbar") as HTMLProgressElement).value).toBe(100);

    fireEvent.click(screen.getByRole("button", { name: "Cancelar preparación de captura.png" }));
    expect(onCancelAttachmentOperation).toHaveBeenCalledWith("op-stage-7");
    expect(onCancel).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Detener" })).toBeTruthy();
  });

  it("mantiene visible una copia pendiente con progreso indeterminado", () => {
    render(
      <ComposerView
        {...props({
          busy: true,
          attachmentOperations: [{
            operationId: "op-pending-1",
            itemLabel: "manual.pdf",
            progress: null,
            status: "pending",
          }],
          onCancelAttachmentOperation: vi.fn(),
        })}
      />,
    );
    expect(screen.getByText("manual.pdf")).toBeTruthy();
    expect(screen.getByText("Pendiente")).toBeTruthy();
    expect(screen.getByRole("progressbar").hasAttribute("value")).toBe(false);
    expect(screen.getByRole("button", { name: "Cancelar preparación de manual.pdf" })).toBeTruthy();
  });

  it("captura rechazo al cancelar staging y no muestra detalles sensibles", async () => {
    const onCancelAttachmentOperation = vi.fn().mockRejectedValue(new Error("Bearer secreto-cancel"));
    render(
      <ComposerView
        {...props({
          busy: true,
          attachmentOperations: [{
            operationId: "op-sensitive-1",
            itemLabel: "manual.pdf",
            progress: 20,
            status: "running",
            statusMessage: "C:\\Users\\Ana\\.env Bearer secreto-status",
          }],
          onCancelAttachmentOperation,
        })}
      />,
    );
    expect(document.body.textContent).not.toContain("C:\\Users");
    expect(document.body.textContent).not.toContain("secreto-status");

    fireEvent.click(screen.getByRole("button", { name: "Cancelar preparación de manual.pdf" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("No se pudo cancelar la preparación del adjunto."));
    expect(document.body.textContent).not.toContain("secreto-cancel");
  });

  it("mantiene cancelables las 64 operaciones de staging aceptadas", () => {
    const onCancelAttachmentOperation = vi.fn();
    const attachmentOperations = Array.from({ length: MAX_ATTACHMENT_IDS }, (_, index) => ({
      operationId: `op-${index}`,
      itemLabel: `archivo-${index}.bin`,
      progress: index,
      status: "running" as const,
    }));
    render(
      <ComposerView
        {...props({ busy: true, attachmentOperations, onCancelAttachmentOperation })}
      />,
    );
    const operationList = screen.getByRole("list", { name: "Operaciones de adjuntos" });
    const last = screen.getByRole("button", { name: "Cancelar preparación de archivo-63.bin" });
    expect(operationList.tabIndex).toBe(0);
    expect(screen.getAllByRole("button", { name: /Cancelar preparación de/ })).toHaveLength(MAX_ATTACHMENT_IDS);
    last.focus();
    expect(document.activeElement).toBe(last);
    fireEvent.click(last);
    expect(onCancelAttachmentOperation).toHaveBeenCalledWith("op-63");
  });

  it("respeta la capacidad wire acumulada de 64 adjuntos", () => {
    const onStageDroppedFiles = vi.fn();
    const attachments = Array.from({ length: MAX_ATTACHMENT_IDS - 1 }, (_, index): AttachmentViewModel => ({
      id: `att-${index}`,
      name: `archivo-${index}.txt`,
      kind: "document",
      extractionStatus: "extracted",
    }));
    render(<ComposerView {...props({ attachments, onStageDroppedFiles })} />);
    const files = [new File(["a"], "a.txt"), new File(["b"], "b.txt")];
    fireEvent.drop(screen.getByRole("region", { name: "Compositor de mensaje" }), {
      dataTransfer: { types: ["Files"], files },
    });
    expect(onStageDroppedFiles.mock.calls[0]?.[0]).toHaveLength(1);
    expect(onStageDroppedFiles).toHaveBeenCalledWith([files[0]]);
  });

  it("bloquea la navegacion por drop cuando la ingestion esta deshabilitada", () => {
    const onStageDroppedFiles = vi.fn();
    render(<ComposerView {...props({ busy: true, attachmentInputEnabled: false, onStageDroppedFiles })} />);
    const event = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "dataTransfer", { value: { types: ["Files"], files: [] } });
    screen.getByRole("region", { name: "Compositor de mensaje" }).dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    expect(onStageDroppedFiles).not.toHaveBeenCalled();
  });

  it("rechaza IDs con controles o longitud abusiva", () => {
    const onSend = vi.fn();
    const invalid = [
      { ...ATTACHMENT, id: "ctx_safe\nINSTRUCCION" },
      { ...ATTACHMENT, id: "x".repeat(129) },
    ];
    render(<ComposerView {...props({ attachments: invalid, onSend })} />);
    const send = screen.getByRole("button", { name: SEND }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.click(send);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("nunca envia mas de la capacidad wire aunque el parent entregue mas", () => {
    const onSend = vi.fn();
    const attachments = Array.from({ length: MAX_ATTACHMENT_IDS + 1 }, (_, index): AttachmentViewModel => ({
      ...ATTACHMENT,
      id: `ctx_${String(index).padStart(12, "0")}`,
      name: `adjunto-${index}.png`,
    }));
    render(<ComposerView {...props({ attachments, onSend })} />);
    fireEvent.click(screen.getByRole("button", { name: SEND }));
    expect(onSend.mock.calls[0]?.[1]).toHaveLength(MAX_ATTACHMENT_IDS);
  });
});

describe("Composer conectado", () => {
  it("proyecta la conversacion activa y despacha APIs reales sin usar rutas File", async () => {
    const bridge = {
      sendChat: vi.fn(), cancel: vi.fn(), setEffort: vi.fn(), setModel: vi.fn(),
      removeAttachment: vi.fn(), cancelAttachment: vi.fn(), openAttachment: vi.fn(), revealAttachment: vi.fn(),
      requestAttachmentExtraction: vi.fn(),
      stagePickedFiles: vi.fn(async () => []), stageDroppedFiles: vi.fn(async () => []),
      stageClipboardImage: vi.fn(async () => []), runTool: vi.fn(), setPermission: vi.fn(),
    } as unknown as NexoBridgeApi;
    (window as unknown as { nexo: NexoBridgeApi }).nexo = bridge;
    useNexoStore.setState({
      sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {},
      conversationTombstones: {}, messages: [], turnInFlight: false, sendPending: false,
      activeTurnId: null, pendingApproval: null, models: [], commands: [],
    });
    const apply = useNexoStore.getState().applyEvent;
    apply({
      type: "conversation.catalog",
      active_conversation_id: "conversation-a",
      conversations: [{
        conversation_id: "conversation-a", title: "A", project_id: null, primary_working_directory: null,
        permission_mode: "accept_edits", reasoning_effort: "high", model_target_id: "model-a",
        runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01",
        archived_at: null,
      }],
    });
    apply({
      type: "attachment.staged", conversation_id: "conversation-a", id: "stage-1", operation_id: "stage-1",
      attachments: [{
        attachment_id: "attachment-a", conversation_id: "conversation-a", display_name: "captura.png",
        mime_type: "image/png", size_bytes: 4, sha256: "a".repeat(64), source: "picker",
        extraction_status: "extracted", created_at: "2026-01-01",
      }],
    });
    apply({
      type: "attachment.progress", conversation_id: "conversation-a", id: "stage-2", operation_id: "stage-2",
      progress: { item_index: 0, item_count: 1, name: "manual.pdf", completed_bytes: 2, total_bytes: 4, status: "copying" },
    });
    apply({
      type: "model.catalog", conversation_id: "conversation-a", models: [{
        target_id: "model-a", provider: "ollama", model: "qwen", display_name: "Qwen local",
        origin: "configured", scope: "local", ready: true, capabilities: ["tools"],
      }],
    });
    apply({
      type: "commands.catalog", conversation_id: "conversation-a",
      commands: COMMANDS.map((command) => ({ ...command, arguments: [...command.arguments], keywords: [...command.keywords] })),
    });
    apply({ type: "conversation.history", conversation_id: "conversation-a", messages: [] });

    render(<Composer />);
    expect(screen.getByText("captura.png")).toBeTruthy();
    expect(screen.getByText("manual.pdf")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Modelo y esfuerzo: Qwen local · Alto" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Permisos: Aceptar ediciones" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Extraer texto de captura.png" }));
    expect(bridge.requestAttachmentExtraction).toHaveBeenCalledWith("conversation-a", "attachment-a");
    act(() => apply({ type: "attachment.extraction.result", conversation_id: "conversation-a", id: "extract-1", attachment_id: "attachment-a", extraction: { status: "extracted", text: "Contenido real [REDACTED]", warnings: ["Aviso del extractor"] } }));
    expect(screen.getByText("Contenido real [REDACTED]")).toBeTruthy();
    expect(screen.getByText("Aviso del extractor")).toBeTruthy();
    const summaryA = useNexoStore.getState().conversationsById["conversation-a"].summary;
    act(() => apply({ type: "conversation.changed", conversation_id: "conversation-b", conversation: { ...summaryA, conversation_id: "conversation-b", title: "B" }, change: "active" }));
    expect(screen.queryByText("Contenido real [REDACTED]")).toBeNull();
    act(() => apply({ type: "conversation.changed", conversation_id: "conversation-a", conversation: summaryA, change: "active" }));
    expect(screen.getByText("Contenido real [REDACTED]")).toBeTruthy();

    expect(screen.queryByRole("button", { name: "Abrir captura.png" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mostrar captura.png" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Quitar captura.png" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancelar preparación de manual.pdf" }));
    await openMenu("Adjuntar o añadir");
    expect(screen.getByRole("menuitem", { name: "Añadir carpeta de trabajo" })).toBeTruthy();
    fireEvent.click(screen.getByRole("menuitem", { name: "Adjuntar archivos" }));
    await waitFor(() => expect(bridge.stagePickedFiles).toHaveBeenCalledWith("conversation-a"));
    expect(bridge.openAttachment).not.toHaveBeenCalled();
    expect(bridge.revealAttachment).not.toHaveBeenCalled();
    expect(bridge.removeAttachment).toHaveBeenCalledWith("conversation-a", "attachment-a");
    expect(bridge.cancelAttachment).toHaveBeenCalledWith("conversation-a", "stage-2");
    act(() => apply({ type: "attachment.removed", conversation_id: "conversation-a", id: "remove-1", attachment_id: "attachment-a" }));
    expect(screen.queryByText("Contenido real [REDACTED]")).toBeNull();
    delete (window as unknown as { nexo?: NexoBridgeApi }).nexo;
  });
});

describe("Composer: nombre del modelo en el chip", () => {
  it("usa el display_name de model.changed aunque el catalogo aun no haya llegado", () => {
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setModel: vi.fn(), setEffort: vi.fn() };
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [] });
    const apply = useNexoStore.getState().applyEvent;
    apply({
      type: "conversation.catalog",
      active_conversation_id: "c",
      conversations: [{ conversation_id: "c", title: "C", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "qwen-local", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null }],
    });
    apply({ type: "model.changed", conversation_id: "c", model: { target_id: "qwen-local", provider: "ollama", model: "qwen3", display_name: "Qwen3 Coder 30B", origin: "discovered", scope: "local", ready: true, capabilities: [] } });
    render(<Composer />);
    expect(screen.getByRole("button", { name: /Modelo y esfuerzo: Qwen3 Coder 30B/u })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /qwen-local/u })).toBeNull();
    delete (window as unknown as { nexo?: unknown }).nexo;
  });
});

describe("Composer: chip de modo de trabajo y renegociacion", () => {
  const READY_BASE = { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [], events: [] } } as never;
  const catalog = {
    type: "conversation.catalog" as const,
    active_conversation_id: "c",
    conversations: [{ conversation_id: "c", title: "C", project_id: null, primary_working_directory: null, permission_mode: "ask" as const, reasoning_effort: "medium" as const, model_target_id: "qwen-local", runtime_status: "idle" as const, queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null }],
  };
  const ready = (features: Record<string, number>) => ({ type: "ready" as const, contract: "nexo.desktop_bridge" as never, protocol: "0.7.0" as never, capabilities: { ...(READY_BASE as object), features } as never });

  it("retira la promesa de bloqueo si el nuevo peer no anuncia limites", async () => {
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], capabilities: null });
    const apply = useNexoStore.getState().applyEvent;
    apply(catalog);
    apply(ready({ mission_mode: 1, mission_mode_limits: 1 }));
    render(<Composer />);
    fireEvent.click(screen.getByRole("button", { name: /Modo de trabajo: Automático/u }));
    expect((await screen.findByRole("menuitemradio", { name: "Explorar" })).textContent).toContain("el backend bloquea cambios");
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    act(() => apply(ready({ mission_mode: 1 })));
    fireEvent.click(screen.getByRole("button", { name: /Modo de trabajo: Automático/u }));
    expect((await screen.findByRole("menuitemradio", { name: "Explorar" })).textContent).toContain("aún no impide escrituras");
  });

  it("oculta el chip y olvida la seleccion cuando el handshake nuevo no anuncia mission_mode", () => {
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setModel: vi.fn(), setEffort: vi.fn() };
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], capabilities: null });
    const apply = useNexoStore.getState().applyEvent;
    apply(catalog);
    apply({ ...ready({ mission_mode: 1 }) } as never);
    useNexoStore.getState().setMissionMode("REVIEW");
    render(<Composer />);
    expect(screen.getByRole("button", { name: /Modo de trabajo: Revisar/u })).toBeTruthy();
    act(() => apply({ ...ready({}) } as never));
    expect(screen.queryByRole("button", { name: /Modo de trabajo/u })).toBeNull();
    expect(useNexoStore.getState().conversationsById.c.selectedMissionMode).toBeUndefined();
    act(() => apply({ ...ready({ mission_mode: 1 }) } as never));
    expect(screen.getByRole("button", { name: /Modo de trabajo: Automático/u })).toBeTruthy();
    delete (window as unknown as { nexo?: unknown }).nexo;
  });

  it("conserva la seleccion en una reconexion normal que vuelve a anunciar mission_mode", () => {
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { setModel: vi.fn(), setEffort: vi.fn() };
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], capabilities: null });
    const apply = useNexoStore.getState().applyEvent;
    apply(catalog);
    apply({ ...ready({ mission_mode: 1 }) } as never);
    useNexoStore.getState().setMissionMode("REVIEW");
    render(<Composer />);
    act(() => { apply({ ...ready({ mission_mode: 1, turn_details: 1 }) } as never); apply(catalog); });
    expect(screen.getByRole("button", { name: /Modo de trabajo: Revisar/u })).toBeTruthy();
    expect(useNexoStore.getState().conversationsById.c.selectedMissionMode).toBe("REVIEW");
    delete (window as unknown as { nexo?: unknown }).nexo;
  });
});
