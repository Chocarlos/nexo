import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, DiagnosticsActionResult } from "../../shared/protocol";
import { isDiagnosticsActionResult } from "../../shared/protocol";
import { normalizeBridgeEvent } from "../../main/ndjson";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useUiStore } from "../uiStore";
import { DiagnosticsActions } from "./DiagnosticsActions";

const listeners = new Set<(event: BridgeEvent) => void>();
const requests = vi.fn((_conversation: string, _kind: string, id: string, _args?: Record<string, unknown>) => id);
const changed = vi.fn();
const value = (extra: Partial<DiagnosticsActionResult> = {}): DiagnosticsActionResult => ({
  operation: "update.list", status: "ok", reason: "managed_runtime_not_configured", approval_id: null, confirmation_token: null, expires_at: null,
  update: null, packages: [], rollback_versions: [], apply_available: false, inbox: "/private/data/updates", ...extra,
});
function emit(index: number, result: DiagnosticsActionResult, conversation?: string) {
  const [owner, , id] = requests.mock.calls[index];
  act(() => listeners.forEach((receive) => receive({ type: "diagnostics.action.result", id, conversation_id: conversation ?? owner, result })));
}
const LICENSE = "Licencia";
const RUNTIME = "Actualizaciones locales del runtime";
/** Las tarjetas nacen plegadas: se abren con su encabezado, como haria una persona. */
const unfold = (name: string) => { fireEvent.click(screen.getByRole("button", { name })); };
async function start() {
  const view = render(<DiagnosticsActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  emit(0, value());
  await screen.findByText("Sin paquetes");
  return view;
}
beforeEach(() => {
  setLanguage("es"); listeners.clear(); requests.mockClear(); changed.mockClear();
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
    requestView: requests as never,
    onEvent: (receive) => { listeners.add(receive); return () => { listeners.delete(receive); }; },
    onSidecarState: () => () => {},
  };
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

it("nace plegado: cada tarjeta explica en una linea lo que hace y el contenido se abre a demanda", async () => {
  await start();
  for (const name of [LICENSE, RUNTIME]) expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("false");
  expect(screen.getByText("Importa o retira el documento de licencia firmado de esta instalación.")).toBeTruthy();
  expect(screen.getByText("Verifica sin red paquetes ZIP + JSON firmados antes de aplicarlos.")).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: "Documento de licencia (JSON firmado)" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Buscar paquetes locales" })).toBeNull();
  unfold(LICENSE);
  expect(screen.getByRole("button", { name: LICENSE }).getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByRole("textbox", { name: "Documento de licencia (JSON firmado)" })).toBeTruthy();
  // Plegar una tarjeta no toca a la otra ni borra lo escrito.
  fireEvent.change(screen.getByRole("textbox", { name: "Documento de licencia (JSON firmado)" }), { target: { value: "borrador" } });
  unfold(LICENSE);
  expect(screen.queryByRole("textbox", { name: "Documento de licencia (JSON firmado)" })).toBeNull();
  unfold(LICENSE);
  expect((screen.getByRole("textbox", { name: "Documento de licencia (JSON firmado)" }) as HTMLTextAreaElement).value).toBe("borrador");
});

it.each([
  ["license", LICENSE, RUNTIME],
  ["updates", RUNTIME, LICENSE],
] as const)("llegar desde Ajustes (%s) deja abierta solo la tarjeta que se buscaba", async (focus, opened, folded) => {
  useUiStore.setState({ diagnosticsFocus: focus });
  try {
    await start();
    expect(screen.getByRole("button", { name: opened }).getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("button", { name: folded }).getAttribute("aria-expanded")).toBe("false");
  } finally {
    useUiStore.setState({ diagnosticsFocus: null });
  }
});

it("muestra el estado en el encabezado aun plegado: edicion de la licencia y paquetes locales", async () => {
  const view = render(<DiagnosticsActions conversationId="a" onChanged={changed} license={{ edition: "free", status: "free", source: "default_free", expires_at: null, degraded_to_free: false, enforcement: "advisory" }} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  expect(screen.getByText("free")).toBeTruthy();
  emit(0, value({ packages: [{ id: "release", version: "9.1.0", channel: "stable", signature_status: "valid" }, { id: "otro", version: "9.2.0", channel: "stable", signature_status: "valid" }] }));
  expect(await screen.findByText("2 paquetes")).toBeTruthy();
  view.unmount();
});

it("explains unsupported targets and never starts network discovery", async () => {
  await start();
  unfold(RUNTIME);
  expect(screen.getByText(/No hay una instalación gestionada configurada/u)).toBeTruthy();
  expect(requests.mock.calls[0][3]).toEqual({ operation: "update.list" });
  expect(screen.queryByRole("button", { name: "Aplicar al runtime" })).toBeNull();
  expect(screen.getByText("/private/data/updates")).toBeTruthy();
  expect(requests).toHaveBeenCalledTimes(1);
});

it("requires a backend grant and typed token before importing; never places the license into result messages", async () => {
  await start();
  unfold(LICENSE);
  const input = screen.getByRole("textbox", { name: "Documento de licencia (JSON firmado)" });
  const secret = '{"private":"signed-document"}';
  expect(screen.getByRole("button", { name: "Importar licencia" }).hasAttribute("disabled")).toBe(true);
  fireEvent.change(input, { target: { value: secret } });
  fireEvent.click(screen.getByRole("button", { name: "Importar licencia" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  expect(requests.mock.calls[1][3]).toEqual({ operation: "license.import", license: secret });
  const grant = value({ operation: "license.import", status: "approval_required", approval_id: "hgrant_private", confirmation_token: "IMPORT-LICENSE", expires_at: "2099-01-01T00:00:00Z" });
  emit(1, grant, "other");
  expect(screen.queryByRole("alertdialog")).toBeNull();
  emit(1, grant);
  const dialog = await screen.findByRole("alertdialog");
  const confirm = within(dialog).getByRole("button", { name: "Confirmar acción" });
  expect(confirm.hasAttribute("disabled")).toBe(true);
  fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "IMPORT-LICENSE" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(3));
  expect(requests.mock.calls[2][3]).toEqual({ operation: "license.import", license: secret, approval_id: "hgrant_private", confirmation_token: "IMPORT-LICENSE" });
  emit(2, value({ operation: "license.import", status: "imported" }));
  // El resultado aparece en la tarjeta de la licencia, no en la de actualizaciones.
  const notice = await screen.findByText("Licencia importada y verificada.");
  expect(notice.closest("[role='status']")).toBeTruthy();
  expect((input as HTMLTextAreaElement).value).toBe("");
  expect(changed).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(secret)).toBeNull();
});

it("cancelling clear never redeems the grant", async () => {
  await start();
  unfold(LICENSE);
  fireEvent.click(screen.getByRole("button", { name: "Retirar licencia" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  emit(1, value({ operation: "license.clear", status: "approval_required", approval_id: "hgrant_clear", confirmation_token: "CONFIRM-CLEAR-LICENSE", expires_at: "2099-01-01T00:00:00Z" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancelar" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  expect(requests).toHaveBeenCalledTimes(2);
  expect(changed).not.toHaveBeenCalled();
});

it("only signed packages on supported targets can be applied", async () => {
  render(<DiagnosticsActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  unfold(RUNTIME);
  emit(0, value({ apply_available: true, reason: "offline_runtime_only", packages: [{ id: "release", version: "9.1.0", channel: "experimental", signature_status: "unsigned-experimental" }] }));
  expect((await screen.findByRole("button", { name: "Aplicar al runtime" })).hasAttribute("disabled")).toBe(true);
  expect(screen.getByText("Sin firma (experimental)")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Verificar paquete" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  expect(requests.mock.calls[1][3]).toEqual({ operation: "update.check", package_id: "release" });
});

it("un paquete firmado se puede aplicar y las copias para deshacer se listan aparte", async () => {
  render(<DiagnosticsActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  unfold(RUNTIME);
  emit(0, value({ apply_available: true, reason: "offline_runtime_only", rollback_versions: ["9.0.0"],
    packages: [{ id: "release", version: "9.1.0", channel: "stable", signature_status: "valid" }] }));
  const apply = await screen.findByRole("button", { name: "Aplicar al runtime" });
  expect(apply.hasAttribute("disabled")).toBe(false);
  expect(screen.getByText("Firma válida")).toBeTruthy();
  expect(screen.getByText("Copias para deshacer")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Deshacer actualización" }));
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
  expect(requests.mock.calls[1][3]).toEqual({ operation: "update.rollback", version: "9.0.0" });
});

it("un fallo de la lista local se muestra como aviso en la tarjeta de actualizaciones", async () => {
  render(<DiagnosticsActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  unfold(RUNTIME);
  const [owner, , id] = requests.mock.calls[0];
  act(() => listeners.forEach((receive) => receive({ type: "error", id, conversation_id: owner, message: "boom" } as BridgeEvent)));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(/La operación fue rechazada o falló/u);
  expect(within(screen.getByRole("group", { name: RUNTIME })).getByRole("alert")).toBe(alert);
});

it("unmount aborts listeners and ignores a late response", async () => {
  const view = render(<DiagnosticsActions conversationId="a" onChanged={changed} />);
  await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
  view.unmount();
  expect(listeners.size).toBe(0);
  emit(0, value());
  expect(changed).not.toHaveBeenCalled();
});

it("normalizes only negotiated valid maintenance results and strips unknown secret fields", () => {
  const event = { type: "diagnostics.action.result", id: "own", conversation_id: "a", result: { ...value(), license: "do-not-forward" } };
  expect(normalizeBridgeEvent(event)).toBeNull();
  const normalized = normalizeBridgeEvent(event, false, false, false, false, false, false, false, false, false, false, false, false, false, false, false, true);
  expect(normalized).not.toBeNull();
  expect(JSON.stringify(normalized)).not.toContain("do-not-forward");
  expect(isDiagnosticsActionResult(value({ status: "approval_required" }))).toBe(false);
  expect(isDiagnosticsActionResult(value({ packages: Array(31).fill({ id: "r", version: "1.0.0", channel: "stable", signature_status: "valid" }) }))).toBe(false);
});
