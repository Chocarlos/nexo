import "../i18n";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { approvalEventToView } from "./ApprovalModal";
import { InlineApprovalView } from "./InlineApproval";

// jsdom no resuelve geometría ni custom properties. Comprobamos las declaraciones
// CSS que coinciden con el DOM real, incluyendo el contexto sin .chat-v1 de Bandeja.
const styles = ["chat.css", "InlineApproval.css"].flatMap((file) => {
  const path = resolve(process.cwd(), "src/renderer/components", file);
  return existsSync(path) ? [readFileSync(path, "utf8")] : [];
});

function declarations(element: Element): Record<string, string> {
  const sheet = document.createElement("style");
  sheet.textContent = styles.join("\n");
  document.head.append(sheet);
  try {
    const result: Record<string, string> = {};
    for (const rule of Array.from(sheet.sheet?.cssRules ?? [])) {
      if (!(rule instanceof CSSStyleRule) || !element.matches(rule.selectorText)) continue;
      for (const property of Array.from(rule.style)) result[property] = rule.style.getPropertyValue(property);
    }
    return result;
  } finally {
    sheet.remove();
  }
}

afterEach(cleanup);

const approval = approvalEventToView({
  type: "approval", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: true,
  confirmation_token: "CONFIRMAR", summary: "Actualizar el parser", files: ["src/parser.ts"],
  diff: "diff --git a/src/parser.ts b/src/parser.ts\n--- a/src/parser.ts\n+++ b/src/parser.ts\n@@ -1 +1 @@\n-antes\n+después\n",
});

describe("A1: estilos autocontenidos de aprobación", () => {
  function mount(inChat: boolean) {
    return render(<div className={inChat ? "chat-v1" : "inbox-detail"}>
      <InlineApprovalView approval={approval} onApprove={vi.fn()} onReject={vi.fn()} />
    </div>);
  }

  it("aplica borde, superficie, radio, espaciado y footer fuera del chat", () => {
    const { container } = mount(false);
    const card = screen.getByRole("region", { name: "Nexo quiere aplicar un parche" });
    expect(declarations(card)).toMatchObject({
      border: "1px solid var(--line2)", "border-radius": "14px", background: "var(--s1)", "box-shadow": "var(--sh)",
    });
    expect(declarations(container.querySelector(".cv-appr-head")!)).toMatchObject({ display: "flex", padding: "14px 16px 10px", gap: "12px" });
    expect(declarations(container.querySelector(".cv-appr-foot")!)).toMatchObject({ display: "flex", padding: "12px 16px 14px", gap: "8px", "flex-wrap": "wrap" });
    expect(declarations(container.querySelector(".cv-appr-foot .grow")!).flex).toBe("1");
    fireEvent.change(screen.getByLabelText("Escribe el token"), { target: { value: "incorrecto" } });
    expect(declarations(screen.getByLabelText("Escribe el token"))["border-color"]).toBe("var(--bad)");
    fireEvent.click(screen.getByRole("button", { name: /Ver cambios/u }));
    const diff = screen.getByRole("table", { name: "Diferencias de src/parser.ts" }).closest(".cv-appr-diff");
    expect(diff).toBeTruthy();
    expect(declarations(diff!)).toMatchObject({ border: "1px solid var(--line)", "border-radius": "12px", background: "var(--main)" });
  });

  it("usa las mismas declaraciones en chat y Bandeja, incluyendo el foco visible", () => {
    const snapshot = (inChat: boolean) => {
      const { container, unmount } = mount(inChat);
      const card = screen.getByRole("region", { name: "Nexo quiere aplicar un parche" });
      card.focus();
      const result = Array.from(container.querySelectorAll('[class*="cv-appr"]')).map(declarations);
      expect(declarations(card)).toMatchObject({ outline: "2px solid var(--acc)", "outline-offset": "2px" });
      unmount();
      return result;
    };
    expect(snapshot(false)).toEqual(snapshot(true));
  });
});
