import "../i18n";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApprovalModalView,
  approvalEventToView,
  type ApprovalEventViewInput,
  type ApprovalModalViewModel,
} from "./ApprovalModal";
import { MAX_ATTACHMENT_IDS } from "./experienceTypes";

afterEach(cleanup);

const SAFE_ATTACHMENT = {
  display_name: "informe.pdf",
  size_bytes: 2048,
  media_type: "application/pdf",
  sha256: "a".repeat(64),
};

const SAFE_EGRESS = {
  destination: "https://api.proveedor.example/v1/messages",
  provider: "Proveedor Seguro",
  model: "modelo-localidad-1",
  retention: "request",
  delivery: "inline",
  attachments: [SAFE_ATTACHMENT],
};

const REAL_PROVIDER_EGRESS = {
  destination: "https://api.anthropic.com",
  provider: "anthropic",
  model: "claude-sonnet-4-5",
  retention: "request",
  delivery: "files",
};



function cloudApprovalFor(
  egress: Record<string, unknown>,
  jobId = "job-adversarial",
): ApprovalModalViewModel {
  const event = {
    type: "approval",
    turn_id: "turn-adversarial",
    job_id: jobId,
    kind: "provider_egress",
    confirm_strict: false,
    summary: "Summary no confiable.",
    files: ["C:\\Users\\Ana\\.env"],
    egress,
  } satisfies ApprovalEventViewInput & Record<string, unknown>;
  return approvalEventToView(event);
}

// Las aprobaciones de parche/accion/plan se deciden en linea: sus casos de seguridad
// (token estricto, identidad turn_id/job_id, reinicio por approvalId, sendPending)
// viven ahora en InlineApproval.test.tsx. Aqui solo queda la salida a la nube.
describe("ApprovalModalView", () => {
  it("normaliza manifests reales de provider egress y permite decidir", () => {
    const onApprove = vi.fn();
    const event = {
      type: "approval",
      turn_id: "turn-provider-real",
      job_id: "job-provider-real",
      kind: "provider_egress",
      confirm_strict: false,
      summary: "No mostrar este resumen.",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        request_id: "request-no-visible",
        manifests: [{
          ...SAFE_ATTACHMENT,
          attachment_id: "attachment-no-visible",
          path: "C:\\Users\\Ana\\informe.pdf",
        }],
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const approval = approvalEventToView(event);

    expect(approval.cloudEgress?.attachments).toHaveLength(1);
    render(<ApprovalModalView approval={approval} onApprove={onApprove} onReject={vi.fn()} />);
    expect(screen.getByText("https://api.anthropic.com")).toBeTruthy();
    expect(screen.getByText("anthropic")).toBeTruthy();
    expect(screen.getByText("claude-sonnet-4-5")).toBeTruthy();
    expect(screen.getByText("request")).toBeTruthy();
    expect(screen.getByText("files")).toBeTruthy();
    expect(screen.getByText("informe.pdf")).toBeTruthy();
    expect(document.body.textContent).not.toContain("request-no-visible");
    expect(document.body.textContent).not.toContain("attachment-no-visible");
    expect(document.body.textContent).not.toContain("C:\\Users\\Ana");

    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    expect(onApprove).toHaveBeenCalledWith(
      { turnId: "turn-provider-real", jobId: "job-provider-real" },
      "",
    );
  });

  it("Esc rechaza (fail-closed) y el boton Rechazar tambien", () => {
    const onReject = vi.fn();
    const approval = approvalEventToView({
      type: "approval", turn_id: "turn-esc", job_id: "job-esc", kind: "cloud_fallback", confirm_strict: false,
      summary: "x", egress: { ...REAL_PROVIDER_EGRESS, attachments: [] },
    } satisfies ApprovalEventViewInput & Record<string, unknown>);
    render(<ApprovalModalView approval={approval} onApprove={vi.fn()} onReject={onReject} />);
    fireEvent.keyDown(screen.getByRole("alertdialog"), { key: "Escape" });
    expect(onReject).toHaveBeenCalledWith({ turnId: "turn-esc", jobId: "job-esc" });
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(onReject).toHaveBeenCalledTimes(2);
  });

  it("permite cloud fallback text-only con attachments vacio", () => {
    const onApprove = vi.fn();
    const event = {
      type: "approval",
      turn_id: "turn-fallback-text",
      job_id: "job-fallback-text",
      kind: "cloud_fallback",
      confirm_strict: false,
      summary: "Fallback de texto.",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        attachments: [],
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;

    render(
      <ApprovalModalView
        approval={approvalEventToView(event)}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByText("Respaldo en la nube")).toBeTruthy();
    expect(screen.getByText("No se enviarán adjuntos.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    expect(onApprove).toHaveBeenCalledWith(
      { turnId: "turn-fallback-text", jobId: "job-fallback-text" },
      "",
    );
  });

  it.each([
    {
      caseName: "provider con ambas colecciones",
      kind: "provider_egress",
      egress: { ...REAL_PROVIDER_EGRESS, manifests: [SAFE_ATTACHMENT], attachments: [SAFE_ATTACHMENT] },
    },
    {
      caseName: "provider sin coleccion",
      kind: "provider_egress",
      egress: { ...REAL_PROVIDER_EGRESS },
    },
    {
      caseName: "provider manifests vacio",
      kind: "provider_egress",
      egress: { ...REAL_PROVIDER_EGRESS, manifests: [] },
    },
    {
      caseName: "provider attachments vacio",
      kind: "provider_egress",
      egress: { ...REAL_PROVIDER_EGRESS, attachments: [] },
    },
    {
      caseName: "fallback con manifests",
      kind: "cloud_fallback",
      egress: { ...REAL_PROVIDER_EGRESS, manifests: [SAFE_ATTACHMENT] },
    },
    {
      caseName: "fallback con ambas colecciones",
      kind: "cloud_fallback",
      egress: { ...REAL_PROVIDER_EGRESS, manifests: [SAFE_ATTACHMENT], attachments: [] },
    },
    {
      caseName: "fallback sin attachments",
      kind: "cloud_fallback",
      egress: { ...REAL_PROVIDER_EGRESS },
    },
    {
      caseName: "provider supera 64 manifests",
      kind: "provider_egress",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        manifests: Array.from({ length: MAX_ATTACHMENT_IDS + 1 }, () => SAFE_ATTACHMENT),
      },
    },
    {
      caseName: "fallback supera 64 attachments",
      kind: "cloud_fallback",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        attachments: Array.from({ length: MAX_ATTACHMENT_IDS + 1 }, () => SAFE_ATTACHMENT),
      },
    },
    {
      caseName: "provider con URL peligrosa",
      kind: "provider_egress",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        destination: "https://user:secret@api.anthropic.com?token=value",
        manifests: [SAFE_ATTACHMENT],
      },
    },
  ] as const)("bloquea fail-closed $caseName", ({ kind, egress }) => {
    const event = {
      type: "approval",
      turn_id: `turn-${kind}`,
      job_id: `job-${kind}`,
      kind,
      confirm_strict: false,
      summary: "Debe bloquearse.",
      egress,
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={approvalEventToView(event)}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it("acepta el limite exacto de 64 items para ambos kinds", () => {
    const providerEvent = {
      type: "approval",
      turn_id: "turn-provider-64",
      job_id: "job-provider-64",
      kind: "provider_egress",
      confirm_strict: false,
      summary: "Provider maximo.",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        manifests: Array.from({ length: MAX_ATTACHMENT_IDS }, () => SAFE_ATTACHMENT),
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const fallbackEvent = {
      type: "approval",
      turn_id: "turn-fallback-64",
      job_id: "job-fallback-64",
      kind: "cloud_fallback",
      confirm_strict: false,
      summary: "Fallback maximo.",
      egress: {
        ...REAL_PROVIDER_EGRESS,
        attachments: Array.from({ length: MAX_ATTACHMENT_IDS }, () => SAFE_ATTACHMENT),
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const provider = approvalEventToView(providerEvent);
    const fallback = approvalEventToView(fallbackEvent);

    expect(provider.cloudEgress?.attachments).toHaveLength(MAX_ATTACHMENT_IDS);
    expect(fallback.cloudEgress?.attachments).toHaveLength(MAX_ATTACHMENT_IDS);
  });

  it.each([
    "http://127.0.0.1:8000/v1/messages",
    "http://localhost/api/messages",
    "http://[::1]:4567/v1/messages",
    "http://localhost:1/v1/messages",
    "http://127.0.0.1:65535/v1/messages",
    "https://api.example.com:1/v1/messages",
    "https://api.example.com:65535/v1/messages",
  ])("acepta destino y puerto seguro en wire y props: %s", (destination) => {
    const wireApproval = cloudApprovalFor({ ...SAFE_EGRESS, destination });
    expect(wireApproval.cloudEgress?.destination).toBe(destination);

    const directApproval = cloudApprovalFor(SAFE_EGRESS);
    render(
      <ApprovalModalView
        approval={{
          ...directApproval,
          cloudEgress: { ...directApproval.cloudEgress!, destination },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByText(destination)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    "http://0.0.0.0:8000/v1/messages",
    "http://192.168.1.10:8000/v1/messages",
    "http://203.0.113.10/v1/messages",
    "http://api.anthropic.com/v1/messages",
    "http://127.0.0.2/v1/messages",
    "http://user@127.0.0.1/v1/messages",
    "http://localhost/v1/messages?debug=1",
    "http://localhost/v1/messages#debug",
    "http://localhost/v1/%6dessages",
    "http://localhost/v1/../api/messages",
    "http://localhost//v1/messages",
    "http://localhost/home/ana",
    "http://localhost/C:archivo.env",
    "https://api.example.com/v1/%6dessages",
    "http://localhost:0/v1/messages",
    "https://api.example.com:0/v1/messages",
    "http://localhost:/v1/messages",
    "https://api.example.com:/v1/messages",
    "http://localhost:00080/v1/messages",
    "https://api.example.com:000443/v1/messages",
    "http://localhost:000000080/v1/messages",
    "http://localhost:65536/v1/messages",
    "https://api.example.com:65536/v1/messages",
  ])("rechaza destino o puerto ambiguo en wire y props: %s", (destination) => {
    const wireApproval = cloudApprovalFor({ ...SAFE_EGRESS, destination });
    expect(wireApproval.cloudEgress).toBeUndefined();

    const directApproval = cloudApprovalFor(SAFE_EGRESS);
    render(
      <ApprovalModalView
        approval={{
          ...directApproval,
          cloudEgress: { ...directApproval.cloudEgress!, destination },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    expect(document.body.textContent).not.toContain(destination);
  });

  it.each([
    "anthropic/claude-3.5",
    "openai/gpt-4o+tools",
    "namespace:model/sub-model_1.0",
  ])("acepta un model ID namespaced seguro: %s", (model) => {
    const wireApproval = cloudApprovalFor({ ...SAFE_EGRESS, model });
    expect(wireApproval.cloudEgress?.model).toBe(model);

    const directApproval = cloudApprovalFor(SAFE_EGRESS);
    render(
      <ApprovalModalView
        approval={{
          ...directApproval,
          cloudEgress: { ...directApproval.cloudEgress!, model },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByText(model)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    "https:/api.example.com/v1",
    "http:/localhost/v1",
    "file:/C:/models/claude",
    "file:C:/models/claude",
    "ns/C:/models/claude",
    "ns/https:/api.example.com/model",
    "ns/http:/localhost/model",
    "ns/file:C:/models/claude",
    "vendor/file:/C:/models/claude",
    "namespace:https:/api.example.com/model",
    "namespace:http:/localhost/model",
    "namespace:file:C:/models/claude",
    "vendor:file:/C:/models/claude",
  ])("rechaza model URI o drive-root en wire y props: %s", (model) => {
    const wireApproval = cloudApprovalFor({ ...SAFE_EGRESS, model });
    expect(wireApproval.cloudEgress).toBeUndefined();

    const directApproval = cloudApprovalFor(SAFE_EGRESS);
    render(
      <ApprovalModalView
        approval={{
          ...directApproval,
          cloudEgress: { ...directApproval.cloudEgress!, model },
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />,
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    expect(document.body.textContent).not.toContain(model);
  });

  it("presenta el batch de egress sin rutas, secretos ni hashes completos", () => {
    const firstHash = "a".repeat(64);
    const secondHash = "b".repeat(64);
    const cloudEvent = {
      type: "approval",
      turn_id: "turn-egress-7",
      job_id: "job-egress-9",
      approval_id: "approval-egress-3",
      kind: "provider_egress",
      confirm_strict: false,
      summary: "C:\\Users\\Ana\\.env Bearer secreto-summary",
      files: ["C:\\Users\\Ana\\informe.pdf"],
      egress: {
        destination: "https://api.proveedor.example/v1/messages",
        provider: "Proveedor Seguro",
        model: "modelo-localidad-1",
        retention: "request",
        delivery: "inline",
        request_id: "request-interno-no-visible",
        authorization: "Bearer secreto-no-visible",
        attachments: [
          {
            display_name: "informe.pdf",
            size_bytes: 2048,
            media_type: "application/pdf",
            sha256: firstHash,
            path: "C:\\Users\\Ana\\informe.pdf",
            api_key: "clave-no-visible",
          },
          {
            display_name: "captura.png",
            size_bytes: 512,
            media_type: "image/png",
            sha256: secondHash,
            path: "/home/ana/captura.png",
          },
        ],
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const onApprove = vi.fn();
    const onReject = vi.fn();
    const approval = approvalEventToView(cloudEvent);
    expect(approval.summary).toBe("Solicitud de salida de datos a un proveedor externo.");

    render(
      <ApprovalModalView
        approval={{
          ...approval,
          files: ["C:\\Users\\Ana\\directo.env"],
          diff: "Bearer secreto-diff-directo",
        }}
        onApprove={onApprove}
        onReject={onReject}
      />,
    );

    expect(screen.getByRole("alertdialog", { name: "Aprobación requerida" })).toBeTruthy();
    expect(screen.getByText("Envío a proveedor externo")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Salida a proveedor externo" })).toBeTruthy();
    expect(screen.getByText("https://api.proveedor.example/v1/messages")).toBeTruthy();
    expect(screen.getByText("Proveedor Seguro")).toBeTruthy();
    expect(screen.getByText("modelo-localidad-1")).toBeTruthy();
    expect(screen.getByText("request")).toBeTruthy();
    expect(screen.getByText("inline")).toBeTruthy();

    const batch = screen.getByRole("list", { name: "Adjuntos que saldrán del dispositivo" });
    expect(batch.querySelectorAll("li")).toHaveLength(2);
    expect(screen.getByText("informe.pdf")).toBeTruthy();
    expect(screen.getByText("captura.png")).toBeTruthy();
    expect(screen.getByText("2048 bytes")).toBeTruthy();
    expect(screen.getByText("application/pdf")).toBeTruthy();
    expect(screen.getByText(`${firstHash.slice(0, 12)}…`)).toBeTruthy();

    const visibleText = document.body.textContent ?? "";
    expect(visibleText).not.toContain("C:\\Users");
    expect(visibleText).not.toContain("/home/ana");
    expect(visibleText).not.toContain(firstHash);
    expect(visibleText).not.toContain("request-interno-no-visible");
    expect(visibleText).not.toContain("Bearer secreto-no-visible");
    expect(visibleText).not.toContain("clave-no-visible");
    expect(visibleText).not.toContain("secreto-summary");
    expect(visibleText).not.toContain("directo.env");
    expect(visibleText).not.toContain("secreto-diff-directo");

    const identity = {
      turnId: "turn-egress-7",
      jobId: "job-egress-9",
    };
    fireEvent.click(screen.getByRole("button", { name: "Aprobar" }));
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(onApprove).toHaveBeenCalledWith(identity, "");
    expect(onReject).toHaveBeenCalledWith(identity);
  });

  it("revalida cloudEgress recibido directamente por la vista", () => {
    const approval = cloudApprovalFor(SAFE_EGRESS);
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={{
          ...approval,
          cloudEgress: {
            ...approval.cloudEgress!,
            destination: "C:\\Users\\Ana\\.env",
            provider: "Bearer secreto",
          },
        }}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
    expect(document.body.textContent).not.toContain("C:\\Users\\Ana");
    expect(document.body.textContent).not.toContain("Bearer secreto");
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it("rechaza cloudEgress sin un kind cloud", () => {
    const cloudEgress = cloudApprovalFor(SAFE_EGRESS).cloudEgress!;
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={{
          identity: { turnId: "turn-orphan", jobId: "job-orphan" },
          kind: "action",
          confirmStrict: false,
          summary: "Accion local.",
          cloudEgress,
        }}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByText("Nube no reconocida")).toBeTruthy();
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(document.body.textContent).not.toContain(cloudEgress.destination);
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("bloquea fail-closed un consentimiento cloud con manifiesto incompleto", () => {
    const incompleteEvent = {
      type: "approval",
      turn_id: "turn-cloud-incomplete",
      job_id: "job-cloud-incomplete",
      kind: "cloud_fallback",
      confirm_strict: false,
      summary: "Solicita fallback cloud.",
      egress: {
        destination: "https://api.proveedor.example/v1/messages",
        provider: "Proveedor Seguro",
        model: "modelo-1",
        retention: "request",
        attachments: [],
      },
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={approvalEventToView(incompleteEvent)}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByText("Respaldo en la nube")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it("rechaza el shape legado cloud_kind aunque kind sea action", () => {
    const invalidCloudEvent = {
      type: "approval",
      turn_id: "turn-cloud-invalid",
      kind: "action",
      cloud_kind: "provider_egress",
      confirm_strict: false,
      summary: "No debe bastar como aprobacion local.",
    } satisfies ApprovalEventViewInput & Record<string, unknown>;
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={approvalEventToView(invalidCloudEvent)}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByText("Nube no reconocida")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it.each(["", "   "])("exige job_id no vacio para una aprobacion cloud (%#)", (jobId) => {
    const approval = cloudApprovalFor(SAFE_EGRESS, jobId);
    const onApprove = vi.fn();
    render(
      <ApprovalModalView
        approval={approval}
        onApprove={onApprove}
        onReject={vi.fn()}
      />,
    );

    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it.each([
    { caseName: "destination ruta Windows", field: "destination", value: "C:\\Users\\Ana\\.env" },
    { caseName: "destination ruta POSIX", field: "destination", value: "/home/ana/.env" },
    { caseName: "destination UNC", field: "destination", value: "\\\\servidor\\share\\archivo" },
    { caseName: "destination userinfo", field: "destination", value: "https://user:pass@api.proveedor.example/v1" },
    { caseName: "destination query", field: "destination", value: "https://api.proveedor.example/v1?key=value" },
    { caseName: "destination fragment", field: "destination", value: "https://api.proveedor.example/v1#region" },
    { caseName: "destination path secreto codificado", field: "destination", value: "https://api.proveedor.example/%74oken" },
    { caseName: "destination separador codificado", field: "destination", value: "https://api.proveedor.example/v1%3Badmin" },
    { caseName: "destination POSIX codificado", field: "destination", value: "https://api.proveedor.example/%2Fhome/ana" },
    { caseName: "destination POSIX doblemente codificado", field: "destination", value: "https://api.proveedor.example/%252Fhome/ana" },
    { caseName: "destination secreto doblemente codificado", field: "destination", value: "https://api.proveedor.example/%2574oken" },
    { caseName: "destination query doblemente codificada", field: "destination", value: "https://api.proveedor.example/%253Fkey%253Dvalue" },
    { caseName: "destination secreto largo codificado", field: "destination", value: `https://api.proveedor.example/${"%41".repeat(40)}` },
    { caseName: "destination drive-relative embebido", field: "destination", value: "https://api.proveedor.example/C:archivo.env" },
    { caseName: "destination root POSIX embebido", field: "destination", value: "https://api.proveedor.example/root/.ssh/id_rsa" },
    { caseName: "destination workspace POSIX embebido", field: "destination", value: "https://api.proveedor.example/workspace/project/.env" },
    { caseName: "destination TLD con guion", field: "destination", value: "https://api.example.-com/v1" },
    { caseName: "destination TLD numerico", field: "destination", value: "https://api.example.123/v1" },
    { caseName: "destination dot segment", field: "destination", value: "https://api.proveedor.example/v1/../secreto" },
    { caseName: "destination control", field: "destination", value: "https://api.proveedor.example/\nextra" },
    { caseName: "destination bidi", field: "destination", value: "https://api.proveedor.example/\u202efalso" },
    { caseName: "destination separador de linea Unicode", field: "destination", value: "https://api.proveedor.example/v1\u2028oculto" },
    { caseName: "destination separador de parrafo Unicode", field: "destination", value: "https://api.proveedor.example/v1\u2029oculto" },
    { caseName: "destination secreto", field: "destination", value: "Bearer credencial" },
    { caseName: "destination fuera de dominio", field: "destination", value: "ftp://api.proveedor.example" },
    { caseName: "provider ruta", field: "provider", value: "/home/ana/provider" },
    { caseName: "provider secreto", field: "provider", value: "Bearer proveedor" },
    { caseName: "provider marcador de access key", field: "provider", value: "access_key" },
    { caseName: "provider bearer snake", field: "provider", value: "bearer_token" },
    { caseName: "provider token id", field: "provider", value: "token_id" },
    { caseName: "provider secret value", field: "provider", value: "secret_value" },
    { caseName: "provider authorization header", field: "provider", value: "authorization_header" },
    { caseName: "provider Google API key", field: "provider", value: "AIzaSyA12345678901234567890123456789012" },
    { caseName: "provider separador", field: "provider", value: "Proveedor|Alterno" },
    { caseName: "provider fuera de dominio", field: "provider", value: "provider@example.com" },
    { caseName: "model ruta Windows", field: "model", value: "C:/models/claude" },
    { caseName: "model ruta POSIX", field: "model", value: "/home/ana/claude" },
    { caseName: "model URL", field: "model", value: "https://api.anthropic.com" },
    { caseName: "model dot segment", field: "model", value: "anthropic/../secret" },
    { caseName: "model whitespace", field: "model", value: "anthropic/claude 3.5" },
    { caseName: "model control", field: "model", value: "anthropic/claude\n3.5" },
    { caseName: "model bidi", field: "model", value: "anthropic/claude\u202e3.5" },
    { caseName: "model fuera del maximo", field: "model", value: `ns/${"m-".repeat(64)}` },
    { caseName: "model secreto", field: "model", value: "token-modelo" },
    { caseName: "model token de alta entropia", field: "model", value: "ghp_abcdefghijklmnopqrstuvwxyz123456" },
    { caseName: "model separador", field: "model", value: "modelo;alterno" },
    { caseName: "model segmento vacio", field: "model", value: "modelo//otro" },
    { caseName: "model fuera de dominio", field: "model", value: "modelo con espacios" },
    { caseName: "retention ruta", field: "retention", value: "C:\\retention" },
    { caseName: "retention secreto", field: "retention", value: "api_key" },
    { caseName: "retention credential id", field: "retention", value: "credential_id" },
    { caseName: "retention separador", field: "retention", value: "request|provider" },
    { caseName: "retention fuera de dominio", field: "retention", value: "para siempre" },
    { caseName: "delivery ruta", field: "delivery", value: "/tmp/upload" },
    { caseName: "delivery secreto", field: "delivery", value: "Bearer upload" },
    { caseName: "delivery password hash", field: "delivery", value: "password_hash" },
    { caseName: "delivery separador", field: "delivery", value: "inline;files" },
    { caseName: "delivery fuera de dominio", field: "delivery", value: "socket" },
  ])("bloquea fail-closed $caseName", ({ field, value }) => {
    const approval = cloudApprovalFor({ ...SAFE_EGRESS, [field]: value });
    const onApprove = vi.fn();
    render(<ApprovalModalView approval={approval} onApprove={onApprove} onReject={vi.fn()} />);

    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
    const approve = screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it.each([
    { caseName: "display_name ruta", field: "display_name", value: "C:\\Users\\Ana\\informe.pdf" },
    { caseName: "display_name secreto", field: "display_name", value: "Bearer secreto.pdf" },
    { caseName: "display_name env sensible", field: "display_name", value: ".env.local" },
    { caseName: "display_name drive-relative", field: "display_name", value: "C:.env" },
    { caseName: "display_name directorio actual", field: "display_name", value: "." },
    { caseName: "display_name separador de linea Unicode", field: "display_name", value: "informe\u2028oculto.pdf" },
    { caseName: "display_name separador de parrafo Unicode", field: "display_name", value: "informe\u2029oculto.pdf" },
    { caseName: "media_type invalido", field: "media_type", value: "application/pdf;token=secreto" },
    { caseName: "sha256 invalido", field: "sha256", value: "a".repeat(63) },
    { caseName: "sha256 demasiado largo", field: "sha256", value: "a".repeat(65) },
  ])("bloquea adjunto con $caseName", ({ field, value }) => {
    const attachment = { ...SAFE_ATTACHMENT, [field]: value };
    const approval = cloudApprovalFor({ ...SAFE_EGRESS, attachments: [attachment] });
    render(<ApprovalModalView approval={approval} onApprove={vi.fn()} onReject={vi.fn()} />);
    expect((screen.getByRole("button", { name: "Aprobar" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("alert").textContent).toContain("manifiesto de salida está incompleto");
  });
});
