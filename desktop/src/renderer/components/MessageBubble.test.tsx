import "../i18n";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AssistantMessage, ErrorMessage } from "../store";
import { useUiStore } from "../uiStore";
import type { AttachmentViewModel } from "./experienceTypes";
import { MessageBubble, type UserMessageView } from "./MessageBubble";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const assistant = (over: Partial<AssistantMessage> = {}): AssistantMessage => ({
  kind: "assistant", id: "a1", turnId: "t1", draftSeq: 0, draftText: "", finalText: null, status: null, streaming: false,
  abandoned: false, phase: null, createdAt: 1_700_000_000_000, phases: [], startedAt: 1_700_000_000_000, endedAt: null, ...over,
});

describe("MessageBubble attachments", () => {
  it("muestra una burbuja solo con adjuntos y autoriza acciones por ID", () => {
    const attachment: AttachmentViewModel = {
      id: "att-image",
      name: "evidencia.png",
      kind: "image",
      extractionStatus: "extracted",
    };
    const message: UserMessageView = {
      kind: "user",
      id: "user-1",
      text: "",
      createdAt: 1,
      attachments: [attachment],
    };
    const onOpen = vi.fn();
    const { container } = render(<MessageBubble message={message} onOpenAttachment={onOpen} />);
    expect(screen.getByText("evidencia.png")).toBeTruthy();
    expect(container.querySelector(".cv-bubble-text")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Abrir evidencia.png" }));
    expect(onOpen).toHaveBeenCalledWith("att-image");
  });

  it("proyecta attachment_refs canonicos del historial sin necesitar un adapter paralelo", () => {
    const message: UserMessageView = {
      kind: "user", id: "history-user", text: "", createdAt: 1,
      attachment_refs: [{
        attachment_id: "att-history", conversation_id: "conversation-a", display_name: "informe.pdf",
        mime_type: "application/pdf", size_bytes: 8, sha256: "a".repeat(64), source: "picker",
        extraction_status: "metadata_only", created_at: "2026-01-01",
      }],
    };
    render(<MessageBubble message={message} />);
    expect(screen.getByText("informe.pdf")).toBeTruthy();
    expect(screen.getByText("Solo metadatos")).toBeTruthy();
  });
});

describe("MessageBubble usuario", () => {
  const user = (over: Partial<UserMessageView> = {}): UserMessageView => ({ kind: "user", id: "u1", text: "Arregla los tests", createdAt: new Date("2026-01-01T14:02:00").getTime(), ...over });

  it("muestra la hora y copia el texto, sin acciones que el runtime no tiene", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<MessageBubble message={user()} />);
    expect(screen.getByText("Arregla los tests")).toBeTruthy();
    expect(screen.getByText(/14:02|2:02/u)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /volver a este punto/iu })).toBeNull();
    expect(screen.queryByRole("button", { name: /bifurcar/iu })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copiar mensaje" }));
    expect(writeText).toHaveBeenCalledWith("Arregla los tests");
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Mensaje copiado"));
  });

  it("no inventa una hora para mensajes restaurados del historial", () => {
    render(<MessageBubble message={user({ id: "history-user-0", createdAt: 0 })} />);
    expect(screen.queryByText(/\d{1,2}:\d{2}/u)).toBeNull();
  });

  it("marca un mensaje no enviado", () => {
    render(<MessageBubble message={user({ rejected: true })} />);
    expect(screen.getByText("No enviado (ocupado)")).toBeTruthy();
  });
});

describe("MessageBubble Nexo", () => {
  it("envía la revisión a la conversación y al parche restaurados", () => {
    const openReviewPatch = vi.spyOn(useUiStore.getState(), "openReviewPatch").mockImplementation(() => {});
    render(<MessageBubble conversationId="conversation-a" message={assistant({
      status: "ok", outcome: "validation_blocked", recoveryActions: ["retry"], reviewPatchId: "patch-a",
    })} />);
    fireEvent.click(screen.getByRole("button", { name: "Revisar el parche" }));
    expect(openReviewPatch).toHaveBeenCalledWith("conversation-a", "patch-a");
  });

  it("solo ofrece diagnóstico si no hay una acción de reintento", () => {
    const navigate = vi.spyOn(useUiStore.getState(), "navigate").mockImplementation(() => {});
    render(<MessageBubble onRetry={vi.fn()} message={assistant({
      status: "error", outcome: "unsafe", recoveryActions: ["view_diagnostic"],
    })} />);
    expect(screen.queryByRole("button", { name: "Reintentar" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Ver diagnóstico" }));
    expect(navigate).toHaveBeenCalledWith("diagnostics");
  });
  it("la respuesta final va sin burbuja y se renderiza como markdown", () => {
    const { container } = render(<MessageBubble message={assistant({ finalText: "Hecho: **listo** con `pilot.pause()`", status: "ok", endedAt: 1_700_000_004_000 })} />);
    expect(container.querySelector(".cv-bubble")).toBeNull();
    expect(screen.getByText("listo").tagName).toBe("STRONG");
    expect(screen.getByText("pilot.pause()").className).toContain("cv-md-code");
  });

  it("sin fases no pinta la fila de pasos", () => {
    render(<MessageBubble message={assistant({ finalText: "ok", status: "ok" })} />);
    expect(screen.queryByRole("button", { name: /Pasos del turno/u })).toBeNull();
  });

  it("construye la fila plegable de pasos con las fases reales y la duracion total", () => {
    const t0 = 1_700_000_000_000;
    const message = assistant({
      finalText: "ok", status: "ok", startedAt: t0, endedAt: t0 + 7000,
      phases: [
        { stage: "interpret", message: "Interpretando tarea…", iteration: 1, at: t0 + 500 },
        { stage: "gather", message: "Leyendo archivos…", iteration: 1, at: t0 + 1500 },
        { stage: "model", message: "Generando respuesta con Qwen3 Coder 30B…", iteration: 1, at: t0 + 3000 },
        { stage: "validate", message: "Validando respuesta…", iteration: 2, at: t0 + 6000 },
      ],
    });
    render(<MessageBubble message={message} />);
    const toggle = screen.getByRole("button", { name: /Pasos del turno/u });
    expect(toggle.getAttribute("aria-label")).toContain("Interpretó la tarea · Leyó archivos · Generó con Qwen3 Coder 30B · Validó");
    expect(toggle.textContent).toContain("7 s");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("list", { name: "Pasos del turno" })).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const list = screen.getByRole("list", { name: "Pasos del turno" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(4);
    expect(items[0].textContent).toContain("Interpretó la tarea");
    expect(items[0].textContent).toContain("Interpretando tarea…");
    expect(items[0].textContent).toContain("1 s");
    expect(items[2].textContent).toContain("Generando respuesta con Qwen3 Coder 30B…");
    expect(items[2].textContent).toContain("3 s");
    expect(items[3].textContent).toContain("iteración 2");
    expect(items[3].textContent).toContain("1 s");
    fireEvent.click(toggle);
    expect(screen.queryByRole("list", { name: "Pasos del turno" })).toBeNull();
  });

  it("no inventa duracion total mientras el turno corre", () => {
    const t0 = 1_700_000_000_000;
    render(<MessageBubble message={assistant({ streaming: true, startedAt: t0, endedAt: null, phase: { stage: "gather", message: "Leyendo archivos…", iteration: 1 }, phases: [{ stage: "gather", message: "Leyendo archivos…", iteration: 1, at: t0 + 200 }] })} />);
    const toggle = screen.getByRole("button", { name: /Pasos del turno/u });
    expect(toggle.textContent).toBe("Leyó archivos");
  });

  it("mientras corre muestra pensando con el mensaje de fase real y el borrador con caret", () => {
    const { container } = render(<MessageBubble message={assistant({ streaming: true, draftText: "Voy a localizar", phase: { stage: "model", message: "Generando respuesta con X…", iteration: 1 } })} />);
    expect(screen.getByText("Generando respuesta con X…")).toBeTruthy();
    expect(container.querySelector(".cv-think svg")).toBeTruthy();
    expect(container.querySelector(".cv-caret")).toBeTruthy();
    expect(screen.getByText(/Voy a localizar/u)).toBeTruthy();
  });

  it("sin fase todavia dice Pensando y al terminar desaparece el indicador y el caret", () => {
    const { container, rerender } = render(<MessageBubble message={assistant({ streaming: true })} />);
    expect(screen.getByText("Pensando…")).toBeTruthy();
    rerender(<MessageBubble message={assistant({ streaming: false, status: "ok", finalText: "fin" })} />);
    expect(screen.queryByText("Pensando…")).toBeNull();
    expect(container.querySelector(".cv-caret")).toBeNull();
  });

  it("un borrador sin mensaje final tras un error es estatico y muestra el estado", () => {
    const { container } = render(<MessageBubble message={assistant({ draftText: "parcial", status: "error" })} />);
    expect(screen.getByText("parcial")).toBeTruthy();
    expect(container.querySelector(".cv-caret")).toBeNull();
    expect(screen.getByRole("group", { name: "El turno terminó con error" }).className).toContain("is-bad");
  });

  it("muestra el estado de un turno cancelado por el usuario o interrumpido", () => {
    const { rerender } = render(<MessageBubble message={assistant({ abandoned: true, status: "cancelled" })} />);
    expect(screen.getByText("Cancelaste este turno")).toBeTruthy();
    rerender(<MessageBubble message={assistant({ status: "cancelled" })} />);
    expect(screen.getByText("Turno interrumpido")).toBeTruthy();
  });

  it("un mensaje de error es una fila act en --bad con el texto real", () => {
    const message: ErrorMessage = { kind: "error", id: "e1", text: "El sidecar rechazó la petición", createdAt: 1 };
    const { container } = render(<MessageBubble message={message} />);
    expect(screen.getByText("El sidecar rechazó la petición")).toBeTruthy();
    expect(container.querySelector(".act.is-bad")).toBeTruthy();
  });

  it("los bloques diff usan el DiffView y los de codigo llevan cabecera con lenguaje y copiar", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const text = [
      "```diff", "diff --git a/x.py b/x.py", "--- a/x.py", "+++ b/x.py", "@@ -1 +1 @@", "-a", "+b", "```",
      "```python", "print(1)", "```",
      "```diff", "+solo una linea", "-otra", "```",
    ].join("\n");
    render(<MessageBubble message={assistant({ finalText: text, status: "ok" })} />);
    expect(screen.getByRole("table", { name: "Diferencias de x.py" })).toBeTruthy();
    expect(screen.getByText("python")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Copiar código" })[0]);
    expect(writeText).toHaveBeenCalledWith("print(1)");
    await waitFor(() => expect(screen.getByText("Copiado")).toBeTruthy());
    // Fragmento de diff sin cabeceras: se colorea como codigo, sin DiffView.
    expect(screen.getByText("+solo una linea").className).toContain("add");
    expect(screen.getAllByRole("table")).toHaveLength(1);
  });

  it("el contenido del modelo nunca se inyecta como HTML", () => {
    const { container } = render(<MessageBubble message={assistant({ finalText: "<img src=x onerror=alert(1)> y <b>negrita</b>", status: "ok" })} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  });
});
