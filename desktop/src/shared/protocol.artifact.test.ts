import { describe, expect, it } from "vitest";
import {
  ATTACHMENT_EXTRACTION_EDIT_FEATURE, EXTRACTION_UPDATE_ERROR_PREFIX, FEATURE_REQUEST_TYPES, MAX_EXTRACTION_CORRECTION_CHARS, REQUEST_TYPES,
  attachmentArtifactOf,
} from "./protocol";

const valid = () => ({
  phase: "ready", depth: "semantic", extractor: "text", preview: "hola", warnings: ["aviso"],
  provenance: { source: "local", mime_type: "text/plain", size_bytes: 4 }, degraded_reason: null, revision: 2, corrected_at: "2026-10-19T12:00:00Z",
});

describe("attachmentArtifactOf", () => {
  it("lee el artifact valido sin compartir referencias con el original", () => {
    const source = { status: "extracted", artifact: valid() };
    const artifact = attachmentArtifactOf(source);
    expect(artifact).toEqual(valid());
    artifact!.warnings.push("otro");
    expect(source.artifact.warnings).toEqual(["aviso"]);
  });

  it("devuelve null si falta, no es objeto o tiene una forma invalida", () => {
    expect(attachmentArtifactOf(undefined)).toBeNull();
    expect(attachmentArtifactOf(null)).toBeNull();
    expect(attachmentArtifactOf({})).toBeNull();
    expect(attachmentArtifactOf({ artifact: "x" })).toBeNull();
    expect(attachmentArtifactOf({ artifact: [] })).toBeNull();
    for (const patch of [
      { phase: 1 }, { depth: null }, { extractor: undefined }, { preview: 5 }, { warnings: "x" }, { warnings: [1] }, { provenance: null },
      { provenance: { source: 1, mime_type: "a/b", size_bytes: 1 } }, { provenance: { source: "local", mime_type: "a/b", size_bytes: 1.5 } },
      { degraded_reason: 5 }, { revision: 0 }, { revision: 1.5 }, { revision: "2" }, { corrected_at: 5 },
    ]) expect(attachmentArtifactOf({ artifact: { ...valid(), ...patch } }), JSON.stringify(patch)).toBeNull();
  });

  it("acepta degraded_reason y corrected_at nulos", () => {
    expect(attachmentArtifactOf({ artifact: { ...valid(), degraded_reason: "sin OCR", corrected_at: null } })).toMatchObject({ degraded_reason: "sin OCR", corrected_at: null });
  });
});

describe("contrato de la feature attachment_extraction_edit", () => {
  it("la peticion es una feature negociada, no core", () => {
    expect(FEATURE_REQUEST_TYPES).toContain("attachment.extraction.update");
    expect((REQUEST_TYPES as readonly string[]).includes("attachment.extraction.update")).toBe(false);
  });

  it("expone los nombres y limites que usan main, preload y el editor", () => {
    expect(ATTACHMENT_EXTRACTION_EDIT_FEATURE).toBe("attachment_extraction_edit");
    expect(EXTRACTION_UPDATE_ERROR_PREFIX).toBe("extraction_update_");
    expect(MAX_EXTRACTION_CORRECTION_CHARS).toBe(100_000);
  });
});
