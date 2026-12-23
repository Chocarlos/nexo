import { i18n } from "../i18n";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { InlineApproval } from "../components/InlineApproval";
import { useNexoStore } from "../store";
import { InboxScreen } from "./InboxScreen";

beforeEach(() => {
  useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, pendingApproval: null, sendPending: false });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: null, conversations: [{
    conversation_id: "a", title: "Conversación del parser", project_id: null, primary_working_directory: null,
    permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null,
    created_at: "2026-10-07T10:00:00Z", updated_at: "2026-10-07T10:00:00Z", archived_at: null,
  }] });
  useNexoStore.getState().applyEvent({
    type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: false,
    summary: "Actualizar el parser", files: ["src/parser.ts", "tests/parser.test.ts"],
  });
});
afterEach(async () => { cleanup(); await i18n.changeLanguage("es"); });

const renderApproval = ({ conversationId }: { conversationId: string }) => <InlineApproval key={conversationId} conversationId={conversationId} />;

describe("A16: dueño único de los datos del detalle de Bandeja", () => {
  it.each(["es", "en"])("muestra una sola vez resumen y archivos con la tarjeta compartida (%s)", async (language) => {
    await i18n.changeLanguage(language);
    render(<InboxScreen renderApproval={renderApproval} />);
    const detail = screen.getByRole("region", { name: language === "es" ? "Detalle de la aprobación" : "Approval details" });
    expect(within(detail).getAllByText("Actualizar el parser")).toHaveLength(1);
    expect(within(detail).getAllByText("src/parser.ts")).toHaveLength(1);
    expect(within(detail).getAllByText("tests/parser.test.ts")).toHaveLength(1);
    const card = within(detail).getByRole("region", { name: language === "es" ? "Nexo quiere aplicar un parche" : "Nexo wants to apply a patch" });
    expect(within(card).getByText("Actualizar el parser")).toBeTruthy();
    expect(within(card).getAllByRole("list")).toHaveLength(1);
    expect(within(detail).queryAllByRole("button", { name: language === "es" ? "Approve" : "Aprobar" })).toHaveLength(0);
    expect(within(detail).getAllByRole("button", { name: language === "es" ? "Aprobar" : "Approve" })).toHaveLength(1);
  });

  it("conserva resumen y archivos si no hay renderer de aprobación", () => {
    render(<InboxScreen />);
    const detail = screen.getByRole("region", { name: "Detalle de la aprobación" });
    expect(within(detail).getAllByText("Actualizar el parser")).toHaveLength(1);
    expect(within(detail).getByText("src/parser.ts")).toBeTruthy();
    expect(within(detail).getByText("Abre la conversación para revisar y decidir.")).toBeTruthy();
  });

  it("conserva el detalle de nube cuando la tarjeta local devuelve null", () => {
    useNexoStore.getState().applyEvent({
      type: "approval", conversation_id: "a", turn_id: "t2", kind: "provider_egress", confirm_strict: false,
      summary: "Enviar contexto autorizado",
    });
    render(<InboxScreen renderApproval={renderApproval} />);
    const detail = screen.getByRole("region", { name: "Detalle de la aprobación" });
    expect(within(detail).getByText("Enviar contexto autorizado")).toBeTruthy();
    expect(within(detail).getByRole("heading", { name: "Enviar datos a un proveedor" })).toBeTruthy();
    expect(within(detail).queryByRole("button", { name: "Aprobar" })).toBeNull();
  });

  it("cambia al dueño de los datos de una acción al filtrar", () => {
    useNexoStore.getState().applyEvent({
      type: "approval", conversation_id: "a", turn_id: "t2", kind: "action", confirm_strict: true,
      confirmation_token: "CONFIRMAR", summary: "Ejecutar comando autorizado",
    });
    render(<InboxScreen renderApproval={renderApproval} />);
    fireEvent.click(screen.getByRole("radio", { name: /Comandos/u }));
    const detail = screen.getByRole("region", { name: "Detalle de la aprobación" });
    expect(within(detail).getAllByText("Ejecutar comando autorizado")).toHaveLength(1);
    expect((within(detail).getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(detail).getByLabelText("Escribe el token"), { target: { value: "CONFIRMAR" } });
    expect((within(detail).getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("el detalle con tarjeta compartida tiene encabezado h2 bajo el h1 de la Bandeja, sin saltos", () => {
    render(<InboxScreen renderApproval={renderApproval} />);
    const detail = screen.getByRole("region", { name: "Detalle de la aprobación" });
    expect(within(detail).getByRole("heading", { level: 2, name: "Nexo quiere aplicar un parche" })).toBeTruthy();
    const levels = screen.getAllByRole("heading").map((heading) => Number(heading.tagName.slice(1)));
    expect(levels[0]).toBe(1);
    levels.forEach((level, index) => { if (index > 0) expect(level - levels[index - 1]!).toBeLessThanOrEqual(1); });
  });
});
