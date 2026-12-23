import "../i18n";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { approvalEventToView } from "./ApprovalModal";
import { ApprovalTitleLevelContext, InlineApprovalView } from "./InlineApproval";

afterEach(cleanup);

const approval = approvalEventToView({
  type: "approval", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: false, summary: "Actualizar el parser", files: ["src/parser.ts"],
});
const NAME = "Nexo quiere aplicar un parche";

describe("título de InlineApproval", () => {
  it("por defecto es un párrafo (chat): sin encabezado", () => {
    render(<InlineApprovalView approval={approval} onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(screen.queryAllByRole("heading")).toHaveLength(0);
    const card = screen.getByRole("region", { name: NAME });
    expect(card.querySelector("p.cv-appr-title")?.textContent).toBe(NAME);
  });

  it("con titleLevel usa ese encabezado y la tarjeta sigue nombrada por él", () => {
    render(<InlineApprovalView approval={approval} titleLevel={3} onApprove={vi.fn()} onReject={vi.fn()} />);
    const heading = screen.getByRole("heading", { level: 3, name: NAME });
    expect(heading.classList.contains("cv-appr-title")).toBe(true);
    expect(within(screen.getByRole("region", { name: NAME })).getByRole("heading", { level: 3 })).toBe(heading);
  });

  it("toma el nivel del contexto y la prop lo sobrescribe", () => {
    const { rerender } = render(
      <ApprovalTitleLevelContext.Provider value={2}>
        <InlineApprovalView approval={approval} onApprove={vi.fn()} onReject={vi.fn()} />
      </ApprovalTitleLevelContext.Provider>,
    );
    expect(screen.getByRole("heading", { level: 2, name: NAME })).toBeTruthy();
    rerender(
      <ApprovalTitleLevelContext.Provider value={2}>
        <InlineApprovalView approval={approval} titleLevel={4} onApprove={vi.fn()} onReject={vi.fn()} />
      </ApprovalTitleLevelContext.Provider>,
    );
    expect(screen.getByRole("heading", { level: 4, name: NAME })).toBeTruthy();
  });
});
