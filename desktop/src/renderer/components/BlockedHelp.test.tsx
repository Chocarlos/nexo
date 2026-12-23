import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { i18n, setLanguage } from "../i18n";
import { BlockedHelp, blockedHelpCode } from "./BlockedHelp";

afterEach(() => { setLanguage("es"); cleanup(); });

describe("ayuda de bloqueos de accion", () => {
  it("reconoce el codigo aunque lleve detalle tras los dos puntos", () => {
    expect(blockedHelpCode("action_intent_not_persisted")).toBe("action_intent_not_persisted");
    expect(blockedHelpCode("action_effect_ambiguous: write_file a1")).toBe("action_effect_ambiguous");
    expect(blockedHelpCode("otro_motivo")).toBeNull();
    expect(blockedHelpCode(undefined)).toBeNull();
  });

  it("explica cada codigo en es y recomienda reanudar por la API local, sin tocar los demas", () => {
    const { container, rerender } = render(<BlockedHelp reason="action_intent_not_persisted" />);
    expect(screen.getByText(/no se pudo guardar/u)).toBeTruthy();
    expect(screen.getByText(/POST \/missions\/<id>\/resume/u)).toBeTruthy();
    // /resume no es un comando de chat: la ayuda no puede pedir que se escriba.
    expect(container.textContent).not.toMatch(/(^|\s)\/resume\b/u);
    rerender(<BlockedHelp reason="action_effect_ambiguous: write_file a1" />);
    expect(container.textContent).not.toMatch(/(^|\s)\/resume\b/u);
    expect(screen.getByText(/No se sabe si/u)).toBeTruthy();
    rerender(<BlockedHelp reason="otro_motivo" />);
    expect(container.textContent).toBe("");
  });

  it("explica en ingles", async () => {
    setLanguage("en");
    render(<BlockedHelp reason="action_effect_ambiguous: write_file a1" />);
    expect(screen.getByText(/unclear whether/u)).toBeTruthy();
    expect(screen.getByText(/POST \/missions\/<id>\/resume/u)).toBeTruthy();
    expect(i18n.language).toBe("en");
  });
});
