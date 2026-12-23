import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { normalizeBridgeEvent } from "./ndjson";

// Misma tabla que tests/test_bridge_attachment_payload.py: si la regla de contenido de Python y la de
// safeExtractedText divergen, una correccion guardada podria quedar sin respuesta en Desktop.
const CASES = (JSON.parse(readFileSync(resolve(process.cwd(), "../docs/contracts/attachment-correction-preview.cases.json"), "utf8")) as {
  cases: Array<{ name: string; text: string; reject: string | null }>;
}).cases;

const base = { type: "attachment.extraction.result", id: "desktop-extraction-update-1", conversation_id: "c", attachment_id: "att-a" };
const artifact = (overrides: Record<string, unknown> = {}) => ({
  phase: "ready", depth: "semantic", extractor: "text", preview: "texto corregido", warnings: ["Preview corregido por el usuario antes del envio."],
  provenance: { source: "local", mime_type: "text/plain", size_bytes: 16 }, degraded_reason: null, revision: 2, corrected_at: "2026-10-19T12:00:00Z", ...overrides,
});
const extraction = (art: unknown, overrides: Record<string, unknown> = {}) => ({
  status: "extracted", text: "texto corregido", display_name: "nota.txt", mime_type: "text/plain", size_bytes: 16, extractor: "text",
  degraded: false, degraded_reason: "", warnings: [], artifact: art, ...overrides,
});
const parse = (value: Record<string, unknown>) => normalizeBridgeEvent({ ...base, extraction: value });

describe("artifact del resultado de extraccion", () => {
  it("acepta la forma exacta de AttachmentArtifactRecord.to_public_dict y la conserva", () => {
    const value = extraction(artifact());
    expect(parse(value)).toEqual({ ...base, extraction: value });
    const uncorrected = extraction(artifact({ revision: 1, corrected_at: null, warnings: [] }));
    expect(parse(uncorrected)).toEqual({ ...base, extraction: uncorrected });
  });

  it("acepta un preview de 100000 caracteres y rechaza uno que excede el limite del renderer", () => {
    const big = "palabra ".repeat(12_500);
    expect(big.length).toBe(100_000);
    expect(parse(extraction(artifact({ preview: big })))).not.toBeNull();
    expect(parse(extraction(artifact({ preview: "x".repeat(140_001) })))).toBeNull();
  });

  it.each(CASES.map((item) => [item.name, item] as const))("tabla compartida (preview): %s", (_name, item) => {
    const accepted = parse(extraction(artifact({ preview: item.text }), { text: "ok" })) !== null;
    expect(accepted).toBe(item.reject === null);
  });

  it.each(CASES.map((item) => [item.name, item] as const))("tabla compartida (text): %s", (_name, item) => {
    const accepted = parse(extraction(artifact(), { text: item.text })) !== null;
    expect(accepted).toBe(item.reject === null);
  });

  it("falla cerrado ante formas invalidas del artifact", () => {
    const bad: unknown[] = [
      null, "texto", [], {}, artifact({ extra: 1 }), { ...artifact(), phase: undefined },
      artifact({ phase: "inventada" }), artifact({ depth: "profunda" }), artifact({ extractor: "a/b" }), artifact({ extractor: "" }),
      artifact({ preview: 5 }), artifact({ preview: "lee /etc/passwd" }), artifact({ preview: "api_key=abc" }), artifact({ preview: "a\u0000b" }),
      artifact({ warnings: "x" }), artifact({ warnings: [1] }), artifact({ warnings: Array.from({ length: 33 }, () => "aviso") }), artifact({ warnings: ["/etc/passwd"] }),
      artifact({ provenance: null }), artifact({ provenance: { source: "cloud", mime_type: "text/plain", size_bytes: 1 } }),
      artifact({ provenance: { source: "local", mime_type: "texto", size_bytes: 1 } }), artifact({ provenance: { source: "local", mime_type: "text/plain", size_bytes: -1 } }),
      artifact({ provenance: { source: "local", mime_type: "text/plain", size_bytes: 1, path: "C:/x" } }),
      artifact({ degraded_reason: 5 }), artifact({ degraded_reason: "ver /home/x" }),
      artifact({ revision: 0 }), artifact({ revision: 1.5 }), artifact({ revision: "2" }), artifact({ revision: Number.MAX_SAFE_INTEGER + 2 }),
      artifact({ corrected_at: "ayer" }), artifact({ corrected_at: 12 }), artifact({ corrected_at: undefined }),
    ];
    for (const value of bad) expect(parse(extraction(value)), JSON.stringify(value)).toBeNull();
  });

  it("el artifact no relaja el resto de la validacion de la extraccion", () => {
    expect(parse(extraction(artifact(), { source_path: "C:\\privado" }))).toBeNull();
    expect(parse(extraction(artifact(), { mime_type: "../x" }))).toBeNull();
  });
});

describe("error de la correccion", () => {
  it("conserva el code estable y el id de la peticion", () => {
    const event = { type: "error", id: "desktop-extraction-update-1", conversation_id: "c", message: "attachment.extraction.update: La extraccion cambio", code: "extraction_update_conflict" };
    expect(normalizeBridgeEvent(event)).toEqual(event);
  });
});
