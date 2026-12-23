import "../i18n";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { ApprovalModal, approvalEventToView, type ApprovalEventViewInput, type ApprovalModalViewModel } from "./ApprovalModal";
import { useApprovalDecisions } from "./approvalDecisions";
import { ApprovalDecisionRows, InlineApproval, InlineApprovalView } from "./InlineApproval";

beforeEach(() => {
  Element.prototype.scrollIntoView = () => undefined;
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  useApprovalDecisions.getState().clear();
});

const base = (over: Partial<ApprovalEventViewInput> = {}): ApprovalModalViewModel =>
  approvalEventToView({ type: "approval", turn_id: "turn-1", job_id: "job-1", kind: "patch", confirm_strict: false, summary: "Aplicar cambio en parser", ...over });

const PATCH = `diff --git a/src/a.ts b/src/a.ts
--- a/src/a.ts
+++ b/src/a.ts
@@ -1,2 +1,2 @@
 igual
-viejo
+nuevo
`;

function view(approval: ApprovalModalViewModel, extra: Partial<React.ComponentProps<typeof InlineApprovalView>> = {}) {
  const onApprove = vi.fn();
  const onReject = vi.fn();
  const utils = render(<InlineApprovalView approval={approval} onApprove={onApprove} onReject={onReject} {...extra} />);
  return { onApprove, onReject, ...utils };
}

describe("InlineApprovalView", () => {
  it("presenta el riesgo real y tolera servidores que no lo informan", () => {
    view(base({ risk_level: "high", risk_class: "DESTRUCTIVE", risk_reason: "Elimina datos" }));
    expect(screen.getByText(/DESTRUCTIVE/)).toBeTruthy();
    expect(screen.getByText(/alto/i)).toBeTruthy();
    cleanup();
    view(base());
    expect(screen.queryByText(/DESTRUCTIVE/)).toBeNull();
  });
  it("muestra titulo por tipo y el summary real, sin inventar riesgo, aprobar siempre ni deshacer", () => {
    const { unmount } = view(base());
    expect(screen.getByText("Nexo quiere aplicar un parche")).toBeTruthy();
    expect(screen.getByText("Aplicar cambio en parser")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Nexo quiere aplicar un parche" })).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/riesgo/i);
    expect(document.body.textContent).not.toMatch(/siempre/i);
    expect(document.body.textContent).not.toMatch(/deshacer/i);
    unmount();
    view(base({ kind: "action" }));
    expect(screen.getByText("Nexo quiere ejecutar una acción")).toBeTruthy();
  });

  it("aprueba y rechaza con la identidad completa turn_id/job_id y sin token", () => {
    const { onApprove, onReject } = view(base());
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(onApprove).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "job-1" }, "");
    expect(onReject).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "job-1" });
  });

  it("preserva job_id vacio y no filtra approval_id al callback wire", () => {
    const approval = base({ job_id: "", approval_id: "interno" } as Partial<ApprovalEventViewInput>);
    expect(approval.identity).toEqual({ turnId: "turn-1", jobId: "" });
    expect(approval.approvalInstanceId).toBe("interno");
    const { onApprove, onReject } = view(approval);
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(onApprove).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "" }, "");
    expect(onReject).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "" });
  });

  it("deshabilita ambas decisiones mientras la resolucion esta pendiente", () => {
    const { onApprove, onReject } = view(base(), { resolving: true });
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    const reject = screen.getByRole("button", { name: "Rechazar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    expect(reject.disabled).toBe(true);
    expect(screen.getByText("Enviando tu decisión…")).toBeTruthy();
    fireEvent.click(approve);
    fireEvent.keyDown(screen.getByRole("region"), { key: "Escape" });
    fireEvent.keyDown(screen.getByRole("region"), { key: "Enter" });
    expect(onApprove).not.toHaveBeenCalled();
    expect(onReject).not.toHaveBeenCalled();
  });

  describe("confirmacion estricta", () => {
    const strict = (over: Partial<ApprovalEventViewInput> = {}) => base({ confirm_strict: true, confirmation_token: "CONFIRMA CAMBIO", ...over });

    it("exige reteclear el token exacto antes de habilitar Aprobar y no lo rellena", () => {
      const { onApprove } = view(strict());
      const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
      const input = screen.getByLabelText("Escribe el token") as HTMLInputElement;
      expect(input.value).toBe("");
      expect(approve.disabled).toBe(true);
      expect((screen.getByLabelText("Token a reescribir (solo lectura)") as HTMLInputElement).readOnly).toBe(true);
      fireEvent.change(input, { target: { value: "CONFIRMA CAMB" } });
      expect(approve.disabled).toBe(true);
      expect(screen.getByText("El token aún no coincide")).toBeTruthy();
      fireEvent.click(approve);
      expect(onApprove).not.toHaveBeenCalled();
      fireEvent.change(input, { target: { value: "CONFIRMA CAMBIO" } });
      expect(approve.disabled).toBe(false);
      expect(screen.getByText("Token correcto")).toBeTruthy();
      fireEvent.click(approve);
      expect(onApprove).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "job-1" }, "CONFIRMA CAMBIO");
    });

    it("Enter en el campo del token aprueba solo si coincide", () => {
      const { onApprove } = view(strict());
      const input = screen.getByLabelText("Escribe el token");
      fireEvent.keyDown(input, { key: "Enter" });
      expect(onApprove).not.toHaveBeenCalled();
      fireEvent.change(input, { target: { value: "CONFIRMA CAMBIO" } });
      fireEvent.keyDown(input, { key: "Enter" });
      expect(onApprove).toHaveBeenCalledTimes(1);
    });

    it("reinicia el token tecleado cuando cambia approvalId aunque turn y job coincidan", () => {
      const first = strict({ approval_id: "approval-1" } as Partial<ApprovalEventViewInput>);
      const { rerender } = render(<InlineApprovalView approval={first} onApprove={vi.fn()} onReject={vi.fn()} />);
      const input = screen.getByLabelText("Escribe el token") as HTMLInputElement;
      fireEvent.change(input, { target: { value: "CONFIRMA CAMBIO" } });
      expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(false);
      rerender(<InlineApprovalView approval={{ ...first, approvalInstanceId: "approval-2" }} onApprove={vi.fn()} onReject={vi.fn()} />);
      expect((screen.getByLabelText("Escribe el token") as HTMLInputElement).value).toBe("");
      expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("el foco inicial va al campo del token", () => {
      view(strict());
      expect(document.activeElement).toBe(screen.getByLabelText("Escribe el token"));
    });
  });

  describe("teclado", () => {
    it("Enter con el foco en la tarjeta aprueba y Esc rechaza", () => {
      const { onApprove, onReject } = view(base());
      const card = screen.getByRole("region");
      expect(document.activeElement).toBe(card);
      fireEvent.keyDown(card, { key: "Enter" });
      expect(onApprove).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "job-1" }, "");
      fireEvent.keyDown(card, { key: "Escape" });
      expect(onReject).toHaveBeenCalledWith({ turnId: "turn-1", jobId: "job-1" });
    });

    it("Enter sobre el boton Rechazar no aprueba (activa el boton)", () => {
      const { onApprove } = view(base());
      fireEvent.keyDown(screen.getByRole("button", { name: "Rechazar" }), { key: "Enter" });
      expect(onApprove).not.toHaveBeenCalled();
    });

    it("no roba el foco al compositor: el Enter para enviar el mensaje no aprueba", () => {
      const composer = document.createElement("textarea");
      document.body.appendChild(composer);
      composer.focus();
      try {
        const { onApprove, onReject } = view(base());
        expect(document.activeElement).toBe(composer);
        fireEvent.keyDown(composer, { key: "Enter" });
        fireEvent.keyDown(composer, { key: "Escape" });
        expect(onApprove).not.toHaveBeenCalled();
        expect(onReject).not.toHaveBeenCalled();
      } finally {
        composer.remove();
      }
    });

    it("no roba el foco al control con el que se navego: un Esc reflejo no rechaza", () => {
      const bell = document.createElement("button");
      document.body.appendChild(bell);
      bell.focus();
      try {
        const { onReject } = view(base());
        expect(document.activeElement).toBe(bell);
        fireEvent.keyDown(bell, { key: "Escape" });
        expect(onReject).not.toHaveBeenCalled();
      } finally {
        bell.remove();
      }
    });

    it("tampoco roba el foco al campo de una aprobacion estricta", () => {
      const composer = document.createElement("textarea");
      document.body.appendChild(composer);
      composer.focus();
      try {
        view(base({ confirm_strict: true, confirmation_token: "CONFIRMA" }));
        expect(document.activeElement).toBe(composer);
      } finally {
        composer.remove();
      }
    });

    it("con el contenedor principal enfocado (nadie usa un control) la tarjeta si toma el foco", () => {
      const main = document.createElement("main");
      main.id = "content";
      main.tabIndex = -1;
      document.body.appendChild(main);
      main.focus();
      try {
        view(base());
        expect(document.activeElement).toBe(screen.getByRole("region"));
      } finally {
        main.remove();
      }
    });

    it("las teclas fuera de la tarjeta no deciden nada", () => {
      const { onApprove, onReject } = view(base());
      fireEvent.keyDown(document.body, { key: "Enter" });
      fireEvent.keyDown(document.body, { key: "Escape" });
      fireEvent.keyDown(window, { key: "Escape" });
      expect(onApprove).not.toHaveBeenCalled();
      expect(onReject).not.toHaveBeenCalled();
    });

    it("Enter con modificador no aprueba", () => {
      const { onApprove } = view(base());
      fireEvent.keyDown(screen.getByRole("region"), { key: "Enter", ctrlKey: true });
      fireEvent.keyDown(screen.getByRole("region"), { key: "Enter", shiftKey: true });
      expect(onApprove).not.toHaveBeenCalled();
    });
  });

  describe("parche con diff", () => {
    it("lista los files y ofrece un DiffView plegable", () => {
      view(base({ files: ["src/a.ts", "src/b.ts"], diff: PATCH }));
      const files = screen.getByRole("list", { name: "Archivos afectados" });
      expect(within(files).getAllByRole("listitem")).toHaveLength(2);
      const toggle = screen.getByRole("button", { name: /Ver cambios/u });
      expect(toggle.getAttribute("aria-expanded")).toBe("false");
      expect(screen.queryByRole("table")).toBeNull();
      fireEvent.click(toggle);
      expect(toggle.getAttribute("aria-expanded")).toBe("true");
      expect(screen.getByRole("table", { name: "Diferencias de src/a.ts" })).toBeTruthy();
      expect(screen.getByText("nuevo")).toBeTruthy();
      fireEvent.click(toggle);
      expect(screen.queryByRole("table")).toBeNull();
    });

    it("sin diff no pinta el desplegable y un diff ilegible se muestra tal cual", () => {
      const { unmount } = view(base({ files: ["x"] }));
      expect(screen.queryByRole("button", { name: /Ver cambios/u })).toBeNull();
      unmount();
      view(base({ diff: "esto no es un diff" }));
      fireEvent.click(screen.getByRole("button", { name: /Ver cambios/u }));
      expect(screen.getByText("No se pudo interpretar el diff; se muestra tal cual.")).toBeTruthy();
      expect(screen.getByText("esto no es un diff")).toBeTruthy();
    });

    it("no ofrece diff para acciones", () => {
      view(base({ kind: "action", diff: PATCH }));
      expect(screen.queryByRole("button", { name: /Ver cambios/u })).toBeNull();
    });
  });

  it("cuenta el tiempo de espera desde startedAt", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T10:00:30Z"));
    view(base(), { startedAt: Date.now() - 12_000 });
    expect(screen.getByText("Esperando tu decisión")).toBeTruthy();
    expect(screen.getByText("0:12")).toBeTruthy();
    act(() => { vi.advanceTimersByTime(3000); });
    expect(screen.getByText("0:15")).toBeTruthy();
  });

  it("nunca se decide en linea una aprobacion cloud o con shape desconocido", () => {
    const cloud = approvalEventToView({
      type: "approval", turn_id: "t", job_id: "j", kind: "provider_egress", confirm_strict: false, summary: "x",
      egress: { destination: "https://api.proveedor.example/v1", provider: "P", model: "m", retention: "request", delivery: "inline", attachments: [] },
    } as ApprovalEventViewInput);
    const { container, unmount } = view(cloud);
    expect(container.textContent).toBe("");
    unmount();
    const legacy = approvalEventToView({ type: "approval", turn_id: "t", kind: "action", cloud_kind: "provider_egress", confirm_strict: false, summary: "x" } as ApprovalEventViewInput);
    const second = view(legacy);
    expect(second.container.textContent).toBe("");
  });
});

// --- Integracion con el store ---
const summary = (id: string): ConversationSummary => ({
  conversation_id: id, title: id, project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium",
  model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
});
const apply = (event: BridgeEvent) => { act(() => { useNexoStore.getState().applyEvent(event); }); };

function resetStore(overrides: Partial<NexoBridgeApi> = {}) {
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {}, messages: [], pendingApproval: null, sendPending: false });
  apply({ type: "conversation.catalog", conversations: [summary("a")], active_conversation_id: "a" });
  const noop = () => undefined;
  const api = { approve: vi.fn(), reject: vi.fn(), sendChat: noop, onEvent: () => noop, onSidecarState: () => noop, ...overrides } as unknown as NexoBridgeApi;
  (window as unknown as { nexo: NexoBridgeApi }).nexo = api;
  return api;
}

describe("InlineApproval (store)", () => {
  afterEach(() => { delete (window as unknown as { nexo?: unknown }).nexo; });

  it("no pinta nada sin aprobacion pendiente ni para egress cloud", () => {
    resetStore();
    const { container } = render(<InlineApproval />);
    expect(container.textContent).toBe("");
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "provider_egress", confirm_strict: false, summary: "x" });
    cleanup();
    const second = render(<InlineApproval />);
    expect(second.container.textContent).toBe("");
  });

  it("aprobar llama al puente con turn_id/job_id vigentes y deja la fila Aprobaste al resolverse", () => {
    const api = resetStore();
    apply({ type: "turn.start", conversation_id: "a", turn_id: "t1" });
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "git commit -am fix" });
    render(<InlineApproval />);
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    expect(api.approve).toHaveBeenCalledWith("a", "t1", "j1", undefined);
    expect(useApprovalDecisions.getState().byTurn["a\u0000t1"]?.[0]).toMatchObject({ decision: "approved", summary: "git commit -am fix", kind: "action" });
    // Mientras se envia la decision la tarjeta queda bloqueada.
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);

    // El runtime la consume: turn.end ok limpia la aprobacion pendiente y aparece la fila.
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    cleanup();
    render(<ApprovalDecisionRows conversationId="a" turnId="t1" />);
    expect(screen.getByText("Aprobaste")).toBeTruthy();
    expect(screen.getByText("git commit -am fix")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /deshacer/i })).toBeNull();
  });

  it("rechazar usa rejectFor y registra Rechazaste", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: false, summary: "Aplicar parche" });
    render(<InlineApproval />);
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(api.reject).toHaveBeenCalledWith("a", "t1", "j1");
    expect(api.approve).not.toHaveBeenCalled();
    cleanup();
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "ok" });
    render(<ApprovalDecisionRows conversationId="a" turnId="t1" />);
    expect(screen.getByText("Rechazaste")).toBeTruthy();
  });

  it("estricta: el puente recibe el token tecleado", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: true, confirmation_token: "BORRAR TODO", summary: "rm" });
    render(<InlineApproval />);
    fireEvent.change(screen.getByLabelText("Escribe el token"), { target: { value: "BORRAR TODO" } });
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    expect(api.approve).toHaveBeenCalledWith("a", "t1", "j1", "BORRAR TODO");
  });

  it("tras un fallo del turno la aprobacion vuelve a estar disponible y la fila previa se oculta", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "reintentable" });
    const { unmount } = render(<InlineApproval />);
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    apply({ type: "turn.end", conversation_id: "a", turn_id: "t1", status: "error" });
    unmount();
    // El gate se conserva (reintento): tarjeta activa, sin fila «Aprobaste» duplicada.
    const both = render(<><InlineApproval /><ApprovalDecisionRows conversationId="a" turnId="t1" /></>);
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText("Aprobaste")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    expect(api.approve).toHaveBeenCalledTimes(2);
    both.unmount();
  });

  it("ignora la decision si el evento vigente cambio (anti-stale)", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "uno" });
    render(<InlineApproval />);
    const approve = screen.getByRole("button", { name: "Aprobar" });
    // Otro evento sustituye al pendiente justo antes del clic, sin que React re-renderice aun.
    act(() => {
      useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, pendingApproval: { ...state.conversationsById.a.pendingApproval!, job_id: "j2" } } }, pendingApproval: { ...state.pendingApproval!, job_id: "j2" } }));
    });
    fireEvent.click(approve);
    expect(api.approve).not.toHaveBeenCalledWith("a", "t1", "j1", expect.anything());
  });

  it("anti-stale real: misma identidad pero evento re-emitido antes del re-render no se decide", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "lo que viste" });
    render(<InlineApproval />);
    const approve = screen.getByRole("button", { name: "Aprobar" });
    // Dentro de un mismo act React no re-renderiza: el clic usa el handler del evento
    // que el usuario estaba viendo, mientras el store ya tiene otro con el mismo t1/j1.
    act(() => {
      useNexoStore.getState().applyEvent({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "action", confirm_strict: false, summary: "otra cosa" });
      approve.click();
    });
    expect(api.approve).not.toHaveBeenCalled();
    expect(useApprovalDecisions.getState().byTurn["a\u0000t1"]).toBeUndefined();
  });

  it("un doble Enter solo envia una decision", () => {
    const api = resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: false, summary: "p" });
    render(<InlineApproval />);
    const card = screen.getByRole("region");
    act(() => {
      card.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      card.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    fireEvent.keyDown(card, { key: "Enter" });
    fireEvent.keyDown(card, { key: "Escape" });
    expect(api.approve).toHaveBeenCalledTimes(1);
    expect(api.reject).not.toHaveBeenCalled();
  });

  it("un kind desconocido no se decide en linea pero el modal lo muestra fail-closed", () => {
    resetStore();
    act(() => {
      useNexoStore.setState((state) => {
        const pendingApproval = { type: "approval", conversation_id: "a", turn_id: "t9", job_id: "j9", kind: "desconocido", confirm_strict: false, summary: "x" } as unknown as NonNullable<typeof state.pendingApproval>;
        return { pendingApproval, conversationsById: { ...state.conversationsById, a: { ...state.conversationsById.a, pendingApproval } } };
      });
    });
    const inline = render(<InlineApproval />);
    expect(inline.container.textContent).toBe("");
    inline.unmount();
    render(<ApprovalModal />);
    expect(screen.getByRole("alertdialog", { name: "Aprobación requerida" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Rechazar" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("el modal ya no se monta para aprobaciones locales y si para cloud", () => {
    resetStore();
    apply({ type: "approval", conversation_id: "a", turn_id: "t1", job_id: "j1", kind: "patch", confirm_strict: false, summary: "local" });
    const local = render(<ApprovalModal />);
    expect(local.container.textContent).toBe("");
    local.unmount();
    apply({
      type: "approval", conversation_id: "a", turn_id: "t2", job_id: "j2", kind: "provider_egress", confirm_strict: false, summary: "x",
      egress: { destination: "https://api.proveedor.example/v1", provider: "P", model: "m", retention: "request", delivery: "inline", manifests: [] },
    } as unknown as BridgeEvent);
    render(<ApprovalModal />);
    expect(screen.getByRole("alertdialog", { name: "Aprobación requerida" })).toBeTruthy();
  });
});
