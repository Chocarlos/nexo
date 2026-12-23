import { afterEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent } from "../../shared/protocol";
import type { NexoBridgeApi, SidecarState } from "../bridge";
import { ExtractionUpdateError, classifyExtractionUpdateError, updateAttachmentExtraction } from "./attachmentExtractionRuntime";

const ARTIFACT = {
  phase: "ready", depth: "semantic", extractor: "text", preview: "texto nuevo", warnings: [],
  provenance: { source: "local", mime_type: "text/plain", size_bytes: 11 }, degraded_reason: null, revision: 2, corrected_at: "2026-10-19T12:00:00Z",
};

function install(withMethod = true) {
  const events = new Set<(event: BridgeEvent) => void>();
  const states = new Set<(state: SidecarState) => void>();
  const update = vi.fn((...args: unknown[]) => String(args[5]));
  const api = {
    ...(withMethod ? { requestAttachmentExtractionUpdate: update } : {}),
    onEvent: (listener: (event: BridgeEvent) => void) => { events.add(listener); return () => events.delete(listener); },
    onSidecarState: (listener: (state: SidecarState) => void) => { states.add(listener); return () => states.delete(listener); },
  } as unknown as NexoBridgeApi;
  (window as unknown as { nexo: NexoBridgeApi }).nexo = api;
  const emit = (event: BridgeEvent) => { for (const listener of [...events]) listener(event); };
  const requestId = () => String(update.mock.calls.at(-1)?.[4]);
  return { update, emit, events, states, requestId };
}

afterEach(() => { delete (window as unknown as { nexo?: unknown }).nexo; vi.useRealTimers(); });

describe("updateAttachmentExtraction", () => {
  it("envia ids, texto y revision, y resuelve con el artifact de la respuesta correlada", async () => {
    const port = install();
    const promise = updateAttachmentExtraction("c", "att", "texto nuevo", 1);
    expect(port.update).toHaveBeenCalledWith("c", "att", "texto nuevo", 1, expect.stringMatching(/^desktop-extraction-update-/u));
    const id = port.requestId();
    // Ruido que no debe resolverlo: otro adjunto, otra conversacion, otro id.
    port.emit({ type: "attachment.extraction.result", id, conversation_id: "c", attachment_id: "otro", extraction: { artifact: ARTIFACT } } as BridgeEvent);
    port.emit({ type: "attachment.extraction.result", id, conversation_id: "otra", attachment_id: "att", extraction: { artifact: ARTIFACT } } as BridgeEvent);
    port.emit({ type: "attachment.extraction.result", id: "ajeno", conversation_id: "c", attachment_id: "att", extraction: { artifact: ARTIFACT } } as BridgeEvent);
    port.emit({ type: "attachment.extraction.result", id, conversation_id: "c", attachment_id: "att", extraction: { status: "extracted", artifact: ARTIFACT } } as BridgeEvent);
    const result = await promise;
    expect(result.artifact.revision).toBe(2);
    expect(result.extraction.status).toBe("extracted");
    expect(port.events.size).toBe(0);
    expect(port.states.size).toBe(0);
  });

  it("un resultado sin artifact valido es un fallo, no un exito silencioso", async () => {
    const port = install();
    const promise = updateAttachmentExtraction("c", "att", "x", 1);
    port.emit({ type: "attachment.extraction.result", id: port.requestId(), conversation_id: "c", attachment_id: "att", extraction: { status: "extracted" } } as BridgeEvent);
    await expect(promise).rejects.toMatchObject({ failure: "failed" });
  });

  it.each([
    ["extraction_update_conflict", "conflict", null],
    ["extraction_update_not_found", "not_found", null],
    ["extraction_update_unavailable", "unavailable", null],
    ["extraction_update_invalid", "invalid", null],
    ["extraction_update_error", "failed", null],
    ["extraction_update_rejected_path", "rejected", "path"],
    ["extraction_update_rejected_secret", "rejected", "secret"],
    ["extraction_update_rejected_inventado", "rejected", null],
  ] as const)("el code %s del runtime se traduce a %s", async (code, failure, reason) => {
    const port = install();
    const promise = updateAttachmentExtraction("c", "att", "x", 1);
    port.emit({ type: "error", id: port.requestId(), conversation_id: "c", message: "attachment.extraction.update: detalle", code } as BridgeEvent);
    await expect(promise).rejects.toMatchObject({ failure, reason });
  });

  it("un error de otra peticion no toca esta", async () => {
    const port = install();
    const promise = updateAttachmentExtraction("c", "att", "x", 1);
    const settled = vi.fn(); void promise.catch(settled);
    port.emit({ type: "error", id: "ajeno", conversation_id: "c", message: "otro", code: "extraction_update_conflict" } as BridgeEvent);
    await Promise.resolve();
    expect(settled).not.toHaveBeenCalled();
    port.emit({ type: "attachment.extraction.result", id: port.requestId(), conversation_id: "c", attachment_id: "att", extraction: { artifact: ARTIFACT } } as BridgeEvent);
    await promise;
  });

  it("sin puente o sin la capacidad responde unavailable sin enviar", async () => {
    await expect(updateAttachmentExtraction("c", "att", "x", 1)).rejects.toMatchObject({ failure: "unavailable" });
    const port = install(false);
    await expect(updateAttachmentExtraction("c", "att", "x", 1)).rejects.toMatchObject({ failure: "unavailable" });
    expect(port.update).not.toHaveBeenCalled();
  });

  it("busy, timeout, cancelacion y desconexion son fallos tipados y liberan los listeners", async () => {
    const port = install();
    const busy = updateAttachmentExtraction("c", "att", "x", 1);
    port.emit({ type: "busy", id: port.requestId(), conversation_id: "c" } as BridgeEvent);
    await expect(busy).rejects.toMatchObject({ failure: "busy" });

    vi.useFakeTimers();
    const slow = updateAttachmentExtraction("c", "att", "x", 1);
    const slowAssertion = expect(slow).rejects.toMatchObject({ failure: "timeout" });
    await vi.advanceTimersByTimeAsync(15_001);
    await slowAssertion;
    vi.useRealTimers();

    const controller = new AbortController();
    const cancelled = updateAttachmentExtraction("c", "att", "x", 1, controller.signal);
    controller.abort();
    await expect(cancelled).rejects.toMatchObject({ failure: "cancelled" });

    const dropped = updateAttachmentExtraction("c", "att", "x", 1);
    for (const listener of port.states) listener("down");
    await expect(dropped).rejects.toMatchObject({ failure: "failed" });
    expect(port.events.size).toBe(0);
    expect(port.states.size).toBe(0);
  });
});

describe("classifyExtractionUpdateError", () => {
  it("conserva un ExtractionUpdateError y reduce lo desconocido a failed", () => {
    const original = new ExtractionUpdateError("conflict");
    expect(classifyExtractionUpdateError(original)).toBe(original);
    expect(classifyExtractionUpdateError(new Error("raro")).failure).toBe("failed");
    expect(classifyExtractionUpdateError("texto").failure).toBe("failed");
    expect(classifyExtractionUpdateError(null).failure).toBe("failed");
    expect(classifyExtractionUpdateError(Object.assign(new Error("x"), { code: "otro_codigo" })).failure).toBe("failed");
  });

  it("nunca decide por el texto del mensaje cuando hay code", () => {
    const error = Object.assign(new Error("conflict conflict busy"), { code: "extraction_update_not_found" });
    expect(classifyExtractionUpdateError(error).failure).toBe("not_found");
  });
});
