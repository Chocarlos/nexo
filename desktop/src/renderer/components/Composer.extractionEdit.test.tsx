import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";
import type { BridgeEvent } from "../../shared/protocol";
import type { NexoBridgeApi, SidecarState } from "../bridge";
import { useNexoStore } from "../store";
import { Composer } from "./Composer";

const READY_BASE = { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [], events: [] } };
const ready = (features: Record<string, number>): BridgeEvent => ({
  type: "ready", contract: "nexo.desktop_bridge", protocol: "0.7.0", capabilities: { ...READY_BASE, features },
} as unknown as BridgeEvent);

const artifact = (overrides: Record<string, unknown> = {}) => ({
  phase: "ready", depth: "semantic", extractor: "text", preview: "Texto original", warnings: [],
  provenance: { source: "local", mime_type: "text/plain", size_bytes: 14 }, degraded_reason: null, revision: 1, corrected_at: null, ...overrides,
});
const resultEvent = (id: string, art: unknown, text = "Texto original"): BridgeEvent => ({
  type: "attachment.extraction.result", id, conversation_id: "c", attachment_id: "att-a",
  extraction: { status: "extracted", text, display_name: "nota.txt", mime_type: "text/plain", size_bytes: 14, extractor: "text", degraded: false, degraded_reason: "", warnings: [], artifact: art },
} as unknown as BridgeEvent);

let listeners: Set<(event: BridgeEvent) => void>;
let states: Set<(state: SidecarState) => void>;
let bridge: { requestAttachmentExtraction: ReturnType<typeof vi.fn>; requestAttachmentExtractionUpdate: ReturnType<typeof vi.fn> };

function deliver(event: BridgeEvent): void {
  act(() => {
    useNexoStore.getState().applyEvent(event);
    for (const listener of [...listeners]) listener(event);
  });
}

function setup(features: Record<string, number>): void {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], capabilities: null });
  const apply = useNexoStore.getState().applyEvent;
  apply({
    type: "conversation.catalog", active_conversation_id: "c",
    conversations: [{ conversation_id: "c", title: "C", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "qwen-local", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null }],
  } as BridgeEvent);
  apply({
    type: "attachment.staged", conversation_id: "c", id: "stage-1", operation_id: "stage-1",
    attachments: [{ attachment_id: "att-a", conversation_id: "c", display_name: "nota.txt", mime_type: "text/plain", size_bytes: 14, sha256: "a".repeat(64), source: "picker", extraction_status: "extracted", created_at: "2026-01-01" }],
  } as BridgeEvent);
  apply(ready(features));
  apply(resultEvent("desktop-attachment-1", artifact()));
}

beforeEach(() => {
  listeners = new Set();
  states = new Set();
  bridge = { requestAttachmentExtraction: vi.fn(), requestAttachmentExtractionUpdate: vi.fn((...args: unknown[]) => String(args[4])) };
  (window as unknown as { nexo: unknown }).nexo = {
    ...bridge,
    onEvent: (listener: (event: BridgeEvent) => void) => { listeners.add(listener); return () => listeners.delete(listener); },
    onSidecarState: (listener: (state: SidecarState) => void) => { states.add(listener); return () => states.delete(listener); },
  } as unknown as NexoBridgeApi;
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

const editButton = () => screen.queryByRole("button", { name: "Editar texto" });
const statusText = () => within(screen.getByRole("region", { name: "Texto extraído del adjunto" })).getByRole("status").textContent;

describe("Composer: edicion de la extraccion y negociacion de la feature", () => {
  it("sin la feature el texto extraido es de solo lectura", () => {
    setup({ mission_mode: 1 });
    render(<Composer />);
    expect(screen.getByText("Texto original")).toBeTruthy();
    expect(editButton()).toBeNull();
  });

  it("con la feature se puede corregir: peticion correlada, resultado del runtime y store actualizado", async () => {
    setup({ attachment_extraction_edit: 1 });
    render(<Composer />);
    fireEvent.click(editButton()!);
    const field = screen.getByRole("textbox", { name: "Texto corregido del adjunto" }) as HTMLTextAreaElement;
    expect(field.value).toBe("Texto original");
    fireEvent.change(field, { target: { value: "Texto corregido" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar corrección" }));

    expect(bridge.requestAttachmentExtractionUpdate).toHaveBeenCalledTimes(1);
    const [conversation, attachment, preview, revision, requestId] = bridge.requestAttachmentExtractionUpdate.mock.calls[0]!;
    expect([conversation, attachment, preview, revision]).toEqual(["c", "att-a", "Texto corregido", 1]);
    expect(requestId).toMatch(/^desktop-extraction-update-/u);

    deliver(resultEvent(requestId as string, artifact({ preview: "Texto corregido", revision: 2, corrected_at: "2026-10-19T12:00:00Z", warnings: ["Preview corregido por el usuario antes del envio."] }), "Texto corregido"));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Texto corregido del adjunto" })).toBeNull());
    expect(statusText()).toBe("Corrección guardada (revisión 2).");
    expect(screen.getByText("Corregido")).toBeTruthy();
    expect(screen.getByText("Revisión 2")).toBeTruthy();
    expect(useNexoStore.getState().conversationsById.c!.attachmentExtractions!["att-a"]).toMatchObject({ text: "Texto corregido" });
  });

  it("un conflicto del runtime conserva el borrador y NO llena la transcripcion de errores", async () => {
    setup({ attachment_extraction_edit: 1 });
    render(<Composer />);
    fireEvent.click(editButton()!);
    fireEvent.change(screen.getByRole("textbox", { name: "Texto corregido del adjunto" }), { target: { value: "mi borrador" } });
    fireEvent.click(screen.getByRole("button", { name: "Guardar corrección" }));
    const requestId = bridge.requestAttachmentExtractionUpdate.mock.calls[0]![4] as string;
    deliver({ type: "error", id: requestId, conversation_id: "c", message: "attachment.extraction.update: La extraccion cambio", code: "extraction_update_conflict" } as BridgeEvent);
    await waitFor(() => expect(statusText()).toContain("El texto cambió en otro lugar"));
    expect((screen.getByRole("textbox", { name: "Texto corregido del adjunto" }) as HTMLTextAreaElement).value).toBe("mi borrador");
    const state = useNexoStore.getState().conversationsById.c!;
    expect(state.messages.some((message) => message.kind === "error")).toBe(false);
    expect(state.activities.some((activity) => activity.kind === "request.error" && activity.requestId === requestId)).toBe(true);
    // Recargar pide la extraccion de nuevo al runtime.
    fireEvent.click(screen.getByRole("button", { name: "Recargar extracción" }));
    expect(bridge.requestAttachmentExtraction).toHaveBeenCalledWith("c", "att-a");
  });

  it("si el nuevo peer deja de anunciar la feature el editor desaparece", () => {
    setup({ attachment_extraction_edit: 1 });
    render(<Composer />);
    expect(editButton()).not.toBeNull();
    act(() => useNexoStore.getState().applyEvent(ready({ mission_mode: 1 })));
    expect(editButton()).toBeNull();
  });

  it("con el sidecar caido no se ofrece corregir aunque la feature estuviera anunciada", () => {
    setup({ attachment_extraction_edit: 1 });
    act(() => useNexoStore.setState({ sidecarState: "reconnecting" }));
    render(<Composer />);
    expect(editButton()).toBeNull();
  });
});
