import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AttachmentList, protocolSafeThumbnailUrl, safeAttachmentName } from "./AttachmentList";
import { MAX_ATTACHMENT_IDS, type AttachmentViewModel } from "./experienceTypes";
import "../i18n";

afterEach(cleanup);

describe("attachment presentation security", () => {
  it("acepta solo URLs de miniatura acotadas y protocol-safe", () => {
    expect(protocolSafeThumbnailUrl("file:///C:/secreto.png")).toBeNull();
    expect(protocolSafeThumbnailUrl("https://example.test/secreto.png")).toBeNull();
    expect(protocolSafeThumbnailUrl("blob:https://app.test/att-1")).toBeNull();
    expect(protocolSafeThumbnailUrl("nexo-thumbnail:att-1")).toBeNull();
    expect(protocolSafeThumbnailUrl("data:image/gif;base64,aaaa")).toBeNull();
    expect(protocolSafeThumbnailUrl(`data:image/png;base64,${"a".repeat(512_001)}`)).toBeNull();
    expect(safeAttachmentName("C:\\privado\\manual.pdf\n")).toBe("manual.pdf");
    expect(safeAttachmentName("foto\u202Egpj.exe")).toBe("foto gpj.exe");
  });

  it("abre, muestra y quita siempre por ID", () => {
    const attachment: AttachmentViewModel = {
      id: "att-safe",
      name: "manual.pdf",
      kind: "document",
      extractionStatus: "pending",
    };
    const onOpen = vi.fn();
    const onReveal = vi.fn();
    const onRemove = vi.fn();
    render(<AttachmentList attachments={[attachment]} onOpen={onOpen} onReveal={onReveal} onRemove={onRemove} />);
    fireEvent.click(screen.getByRole("button", { name: "Abrir manual.pdf" }));
    fireEvent.click(screen.getByRole("button", { name: "Mostrar manual.pdf" }));
    fireEvent.click(screen.getByRole("button", { name: "Quitar manual.pdf" }));
    expect(onOpen).toHaveBeenCalledWith("att-safe");
    expect(onReveal).toHaveBeenCalledWith("att-safe");
    expect(onRemove).toHaveBeenCalledWith("att-safe");
    expect(screen.getByRole("status").getAttribute("aria-live")).toBe("polite");
  });

  it("solicita extracción solo cuando se proporciona el callback", () => {
    const attachment: AttachmentViewModel = { id: "att-extract", name: "manual.pdf", kind: "document", extractionStatus: "pending" };
    const onRequestExtraction = vi.fn();
    const { rerender } = render(<AttachmentList attachments={[attachment]} />);
    expect(screen.queryByRole("button", { name: "Extraer texto de manual.pdf" })).toBeNull();
    rerender(<AttachmentList attachments={[attachment]} onRequestExtraction={onRequestExtraction} />);
    fireEvent.click(screen.getByRole("button", { name: "Extraer texto de manual.pdf" }));
    expect(onRequestExtraction).toHaveBeenCalledWith("att-extract");
  });

  it("no expone acciones para un ID malformado", () => {
    const attachment: AttachmentViewModel = {
      id: "ctx_safe\ninyectado",
      name: "reporte.txt",
      kind: "document",
      extractionStatus: "failed",
    };
    render(<AttachmentList attachments={[attachment]} onOpen={vi.fn()} onReveal={vi.fn()} onRemove={vi.fn()} />);
    const status = screen.getByRole("status");
    expect(status.classList.contains("is-failed")).toBe(true);
    expect(status.classList.contains("is-error")).toBe(false);
    expect(screen.queryByRole("button", { name: "Abrir reporte.txt" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mostrar reporte.txt" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Quitar reporte.txt" })).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("renderiza los 64 adjuntos aceptados por el contrato", () => {
    const attachments = Array.from({ length: MAX_ATTACHMENT_IDS }, (_, index): AttachmentViewModel => ({
      id: `att-${index}`,
      name: `archivo-${index}.txt`,
      kind: "document",
      extractionStatus: "pending",
    }));
    render(<AttachmentList attachments={attachments} />);
    expect(screen.getByText("archivo-63.txt")).toBeTruthy();
    expect(screen.queryByText(/adjuntos adicionales no mostrados/)).toBeNull();
  });
});
