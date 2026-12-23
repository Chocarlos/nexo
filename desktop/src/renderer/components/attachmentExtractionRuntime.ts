// Correccion de la extraccion de un adjunto (feature `attachment_extraction_edit`): una peticion, una respuesta.
// El runtime responde con `attachment.extraction.result` (ya con el artefacto actualizado) o con un `error`
// cuyo `code` estable (prefijo `extraction_update_`) decide el mensaje; nunca se interpreta el texto del error.
import { attachmentArtifactOf, EXTRACTION_UPDATE_ERROR_PREFIX, type AttachmentArtifactView } from "../../shared/protocol";
import { getBridge } from "../bridge";
import { runRuntimeRequest } from "../runtimeTool";

export type ExtractionUpdateFailure =
  | "conflict" | "not_found" | "unavailable" | "invalid" | "rejected" | "busy" | "timeout" | "cancelled" | "failed";
export type RejectedReason = "type" | "length" | "control" | "secret" | "scheme" | "path" | "url";

const REJECTED_REASONS: ReadonlySet<string> = new Set<RejectedReason>(["type", "length", "control", "secret", "scheme", "path", "url"]);
const DIRECT_FAILURES: ReadonlySet<string> = new Set(["conflict", "not_found", "unavailable", "invalid"]);

export class ExtractionUpdateError extends Error {
  constructor(readonly failure: ExtractionUpdateFailure, readonly reason: RejectedReason | null = null) {
    super(failure);
    this.name = "ExtractionUpdateError";
  }
}

/** Traduce lo que rechaza `runRuntimeRequest` (codigo del bridge o fallo de transporte) a un fallo tipado. */
export function classifyExtractionUpdateError(error: unknown): ExtractionUpdateError {
  if (error instanceof ExtractionUpdateError) return error;
  const code = (error as { code?: unknown } | null)?.code;
  if (typeof code === "string" && code.startsWith(EXTRACTION_UPDATE_ERROR_PREFIX)) {
    const suffix = code.slice(EXTRACTION_UPDATE_ERROR_PREFIX.length);
    if (DIRECT_FAILURES.has(suffix)) return new ExtractionUpdateError(suffix as ExtractionUpdateFailure);
    if (suffix.startsWith("rejected_")) {
      const reason = suffix.slice("rejected_".length);
      return new ExtractionUpdateError("rejected", REJECTED_REASONS.has(reason) ? (reason as RejectedReason) : null);
    }
    return new ExtractionUpdateError("failed");
  }
  const message = error instanceof Error ? error.message : "";
  if (message === "busy" || message === "timeout" || message === "cancelled") return new ExtractionUpdateError(message);
  if (message === "unavailable") return new ExtractionUpdateError("unavailable");
  return new ExtractionUpdateError("failed");
}

export interface ExtractionUpdateResult {
  readonly extraction: Record<string, unknown>;
  readonly artifact: AttachmentArtifactView;
}

export async function updateAttachmentExtraction(
  conversationId: string,
  attachmentId: string,
  preview: string,
  expectedRevision: number,
  signal?: AbortSignal,
): Promise<ExtractionUpdateResult> {
  const bridge = getBridge();
  const send = bridge?.requestAttachmentExtractionUpdate;
  if (!bridge || !send) throw new ExtractionUpdateError("unavailable");
  try {
    const extraction = await runRuntimeRequest(
      conversationId,
      (id) => { send.call(bridge, conversationId, attachmentId, preview, expectedRevision, id); },
      (event) => (event.type === "attachment.extraction.result" && event.attachment_id === attachmentId ? { ...event.extraction } : undefined),
      { signal, requestId: `desktop-extraction-update-${globalThis.crypto.randomUUID()}` },
    );
    const artifact = attachmentArtifactOf(extraction);
    if (!artifact) throw new ExtractionUpdateError("failed");
    return { extraction, artifact };
  } catch (error) {
    throw classifyExtractionUpdateError(error);
  }
}
