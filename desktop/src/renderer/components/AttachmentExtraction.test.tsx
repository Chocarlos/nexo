import { cleanup, getDefaultNormalizer, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import "../i18n";
import { AttachmentExtraction } from "./AttachmentExtraction";

afterEach(cleanup);

describe("AttachmentExtraction", () => {
  it("presenta el texto y los avisos que devuelve el protocolo", () => {
    render(<AttachmentExtraction name="manual.pdf" extraction={{ status: "extracted", text: "Primera línea\nSegunda línea", warnings: ["Página 2 incompleta"] }} />);
    expect(screen.getByRole("region", { name: "Texto extraído del adjunto" })).toBeTruthy();
    // El texto conserva sus saltos de línea dentro del <pre> (el normalizador por defecto los colapsaría).
    expect(screen.getByText("Primera línea\nSegunda línea", { normalizer: getDefaultNormalizer({ collapseWhitespace: false }) }).tagName).toBe("PRE");
    expect(screen.getByText("Página 2 incompleta")).toBeTruthy();
    expect(screen.getByText("Extraído")).toBeTruthy();
  });

  it("limita contenido inseguro y representa resultados sin texto", () => {
    render(<AttachmentExtraction extraction={{ status: "metadata_only", text: "\u202E", degraded: true, degraded_reason: "sin texto" }} />);
    expect(screen.getByText("No se encontró texto extraíble.")).toBeTruthy();
    expect(screen.getByText("sin texto")).toBeTruthy();
  });
});
