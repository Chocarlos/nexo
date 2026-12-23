// A4: jsdom comprueba la agrupación y las reglas; la geometría se verifica en navegador.
import { cleanup, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { ComposerView, type ComposerViewProps } from "./Composer";

const composerCss = readFileSync(resolve(process.cwd(), "src/renderer/components/composer.css"), "utf8");

afterEach(() => {
  cleanup();
  setLanguage("es");
});

const props: ComposerViewProps = {
  busy: false,
  turnInFlight: false,
  attachments: [],
  commands: [],
  effort: "xhigh",
  modelId: "modelo-largo",
  models: [{ target_id: "modelo-largo", display_name: "Modelo con un nombre muy largo para comprobar el recorte", provider: "ollama", scope: "local", origin: "discovered", model: "modelo", ready: true, capabilities: [] }],
  permissionMode: "ask",
  onSend: vi.fn(),
  onCancel: vi.fn(),
  onPickAttachments: vi.fn(),
  onRemoveAttachment: vi.fn(),
  onEffortChange: vi.fn(),
  onModelChange: vi.fn(),
  onPermissionModeChange: vi.fn(),
};

describe("A4: acciones del compositor", () => {
  for (const variant of ["conversation", "home"] as const) {
    it.each([false, true])(`mantiene modelo y envío/detención juntos en ${variant} (en curso: %s)`, (turnInFlight) => {
      setLanguage("es");
      render(<ComposerView {...props} variant={variant} turnInFlight={turnInFlight} busy={turnInFlight} />);
      const actions = screen.getByRole("group", { name: "Modelo y envío" });
      const model = within(actions).getByRole("button", { name: /Modelo y esfuerzo:/ });
      const send = within(actions).getByRole("button", { name: turnInFlight ? "Detener" : "Enviar (Enter)" });
      expect(model.parentElement).toBe(actions);
      expect(send.parentElement).toBe(actions);
      expect(within(actions).queryByText("/ comandos · @ archivos")).toBeNull();
      expect(within(actions).queryByRole("button", { name: /Permisos:/ })).toBeNull();

      // Las consultas de contenedor no se ejecutan en jsdom; sí estas reglas base.
      const style = document.createElement("style");
      style.textContent = composerCss.split("@container")[0];
      document.head.append(style);
      try {
        const layout = getComputedStyle(actions);
        expect(layout.display).toBe("flex");
        expect(layout.flexWrap).toBe("nowrap");
        expect(layout.marginInlineStart).toBe("auto");
        expect(layout.minWidth).toBe("0");
        expect(getComputedStyle(model).flexShrink).toBe("1");
        expect(getComputedStyle(send).flexShrink).toBe("0");
      } finally {
        style.remove();
      }
    });
  }
});
