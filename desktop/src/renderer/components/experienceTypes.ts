export interface PublicCommandDescriptor {
  readonly name: string;
  readonly description: string;
  readonly usage: string;
  readonly arguments: readonly string[];
  readonly keywords: readonly string[];
  readonly available: boolean;
}

// Capacidad del contrato de wire de adjuntos. Los componentes importan esta
// unica constante para no crear limites divergentes en envio, staging o vista.
export const MAX_ATTACHMENT_IDS = 64;

export type AttachmentKind = "image" | "document";
export type AttachmentExtractionStatus =
  | "pending"
  | "extracted"
  | "truncated"
  | "metadata_only"
  | "unsupported"
  | "failed";

// DTOs de vista: el adapter App/store valida y traduce el protocolo canonico.
// No se persisten ni constituyen un segundo contrato de dominio.
export interface AttachmentViewModel {
  readonly id: string;
  readonly name: string;
  readonly kind: AttachmentKind;
  readonly mimeType?: string;
  readonly thumbnailUrl?: string | null;
  readonly extractionStatus: AttachmentExtractionStatus;
  readonly extractionMessage?: string | null;
}

export type AttachmentOperationStatus = "pending" | "running" | "completed" | "failed" | "cancelled";

export interface AttachmentOperationViewModel {
  readonly operationId: string;
  readonly itemLabel: string;
  readonly progress: number | null;
  readonly status: AttachmentOperationStatus;
  readonly statusMessage?: string | null;
}

export type EffortLevel = "none" | "low" | "medium" | "high" | "xhigh";

const OPAQUE_ATTACHMENT_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;

export function isOpaqueAttachmentId(value: string): boolean {
  return OPAQUE_ATTACHMENT_ID.test(value);
}
