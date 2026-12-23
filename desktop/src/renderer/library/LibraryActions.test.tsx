import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LibraryActionResult, LibraryView } from "../../shared/protocol";
import { isLibraryActionResult, pickLibraryActionResult } from "../../shared/protocol";
import { setLanguage } from "../i18n";
import { LibraryActions } from "./LibraryActions";
import type { LibraryActionsPort } from "./libraryActionsPort";

const view = (): LibraryView => ({
  project_root: "/repo",
  skills: { invalid: 0, entries: [{ id: "mi-skill", name: "Mi Skill", version: "1.0.0", description: "x", source: "workspace", status: "available",
    reason: null, enabled: true, digest_sha256: "e".repeat(64), tools: [], trust_level: "declarative", allowed_modes: [] }] },
  extras: { installed: [], catalog: [] },
  plugins: { entries: [], allowlist_active: false, workspace_plugins_enabled: false },
  mcp: { protocol_version: "2025-06-18", tools: [], pending_approvals: [], pending_error: null, command: "python -m nexo.mcp_server" },
});
const preview = (over: Partial<LibraryActionResult> = {}): LibraryActionResult => ({
  action: "install_skill", status: "approval_required", item_id: "nueva", name: "Nueva Skill", version: "2.0.0", digest_sha256: "a".repeat(64),
  review: { source: "local_zip", destination: "/project/skills/nueva", origin: "/downloads/nueva.zip", files: ["manifest.json", "SKILL.md"], archive_files: ["manifest.json", "SKILL.md"], state_files: ["/project/skills/state.json"], permissions: { tools: ["read_file"] } },
  size_bytes: 120, file_count: 3, tools: ["read_file"], trust_level: "declarative", approval_id: "g1", confirmation_token: "install_skill nueva",
  expires_at: "2026-10-24T00:05:00Z", ...over,
});
const done = (status: LibraryActionResult["status"]) => preview({ status, approval_id: null, confirmation_token: null, expires_at: null });

function fakePort() {
  return { pick: vi.fn<LibraryActionsPort["pick"]>(), prepareRemoval: vi.fn<LibraryActionsPort["prepareRemoval"]>(), commit: vi.fn<LibraryActionsPort["commit"]>() };
}
beforeEach(() => setLanguage("es"));
afterEach(() => cleanup());

describe("Biblioteca: instalar y retirar paquetes con confirmación explícita", () => {
  it("conserva las 31 herramientas y el plan completo sin compartir referencias", () => {
    const original = preview({ tools: Array.from({ length: 31 }, (_, i) => `tool_${i}`) });
    expect(isLibraryActionResult(original)).toBe(true);
    const picked = pickLibraryActionResult(original);
    picked.review!.files.length = 0;
    expect(original.review!.files).toHaveLength(2);
    expect(picked.tools).toHaveLength(31);
  });

  it("bloquea confirmar cuando falta el plan completo", async () => {
    const port = fakePort();
    port.pick.mockResolvedValue(preview({ review: undefined }));
    render(<LibraryActions conversationId="a" view={view()} onChanged={vi.fn()} port={port} />);
    fireEvent.click(screen.getByRole("button", { name: "Instalar Skill desde ZIP…" }));
    await screen.findByRole("region", { name: "Revisar y confirmar" });
    fireEvent.change(screen.getByLabelText("Escribe la confirmación"), { target: { value: "install_skill nueva" } });
    const approve = screen.getByRole("button", { name: "Confirmar operación" });
    expect(approve.getAttribute("disabled") ?? approve.getAttribute("aria-disabled")).not.toBeNull();
    fireEvent.click(approve);
    expect(port.commit).not.toHaveBeenCalled();
  });
  it("instalar exige escribir el token exacto y refresca la biblioteca al confirmar", async () => {
    const port = fakePort(); const onChanged = vi.fn();
    port.pick.mockResolvedValue(preview());
    port.commit.mockResolvedValue(done("installed"));
    render(<LibraryActions conversationId="a" view={view()} onChanged={onChanged} port={port} />);
    fireEvent.click(screen.getByRole("button", { name: "Instalar Skill desde ZIP…" }));
    const review = await screen.findByRole("region", { name: "Revisar y confirmar" });
    expect(review.textContent).toContain(`SHA-256 ${"a".repeat(64)}`);
    expect(review.textContent).toContain("Herramientas declaradas: read_file");
    const approve = screen.getByRole("button", { name: "Confirmar operación" });
    expect(approve.getAttribute("disabled") ?? approve.getAttribute("aria-disabled")).not.toBeNull();
    fireEvent.change(screen.getByLabelText("Escribe la confirmación"), { target: { value: "install_skill nueva" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirmar operación" }));
    await waitFor(() => expect(port.commit).toHaveBeenCalledTimes(1));
    expect(port.commit.mock.calls[0].slice(0, 4)).toEqual(["a", preview(), true, "install_skill nueva"]);
    expect(await screen.findByText("Paquete instalado y verificado")).toBeTruthy();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("rechazar no cambia nada, retirar pide su propia vista previa y un fallo se anuncia", async () => {
    const port = fakePort(); const onChanged = vi.fn();
    port.prepareRemoval.mockResolvedValue(preview({ action: "remove_skill", item_id: "mi-skill", name: "Mi Skill", confirmation_token: "remove_skill mi-skill" }));
    port.commit.mockResolvedValueOnce(done("cancelled")).mockRejectedValueOnce(new Error("library.action.commit: ValueError"));
    render(<LibraryActions conversationId="a" view={view()} onChanged={onChanged} port={port} />);
    fireEvent.click(screen.getByRole("button", { name: "Retirar Mi Skill" }));
    await screen.findByRole("region", { name: "Revisar y confirmar" });
    expect(port.prepareRemoval.mock.calls[0].slice(0, 3)).toEqual(["a", "remove_skill", "mi-skill"]);
    fireEvent.click(screen.getByRole("button", { name: "Rechazar" }));
    expect(await screen.findByText("Operación rechazada sin cambios")).toBeTruthy();
    expect(port.commit.mock.calls[0][2]).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Retirar Mi Skill" }));
    await screen.findByRole("region", { name: "Revisar y confirmar" });
    fireEvent.change(screen.getByLabelText("Escribe la confirmación"), { target: { value: "remove_skill mi-skill" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirmar operación" }));
    expect((await screen.findByRole("alert")).textContent).toContain("No se pudo completar la operación");
  });

  it("un motor ocupado se explica con un motivo accionable, no con el fallo genérico", async () => {
    const port = fakePort();
    port.prepareRemoval.mockRejectedValue(new Error("library.action.prepare: engine_busy"));
    render(<LibraryActions conversationId="a" view={view()} onChanged={vi.fn()} port={port} />);
    fireEvent.click(screen.getByRole("button", { name: "Retirar Mi Skill" }));
    expect((await screen.findByRole("alert")).textContent).toContain("El motor está ocupado");
  });

  it("cancelar el diálogo nativo no muestra vista previa ni error", async () => {
    const port = fakePort();
    port.pick.mockResolvedValue(null);
    render(<LibraryActions conversationId="a" view={view()} onChanged={vi.fn()} port={port} />);
    fireEvent.click(screen.getByRole("button", { name: "Instalar extra desde ZIP…" }));
    await waitFor(() => expect(port.pick).toHaveBeenCalledWith("a", "extra", expect.anything()));
    expect(screen.queryByRole("region", { name: "Revisar y confirmar" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

it("plugin: muestra autoridad Python, instalación desactivada y activación separada", async () => {
  const port = fakePort();
  const managed = view();
  managed.plugins.entries.push({ id: "demo", name: "Demo", version: "1.0.0", description: "", status: "disabled", reason: "reinicio", digest_sha256: "a".repeat(64), commands: ["/demo"], source: "managed", path: "demo.py" });
  port.pick.mockResolvedValue(null);
  port.prepareRemoval.mockResolvedValue(preview({ action: "enable_plugin", item_id: "demo", confirmation_token: "enable_plugin demo" }));
  port.commit.mockResolvedValue(done("enabled"));
  render(<LibraryActions conversationId="a" view={managed} onChanged={vi.fn()} port={port} pluginsSupported />);
  expect(screen.getByText(/ejecutan Python con los permisos/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Instalar plugin desde ZIP…" }));
  await waitFor(() => expect(port.pick).toHaveBeenCalledWith("a", "plugin", expect.anything()));
  await waitFor(() => expect(screen.getByRole("button", { name: "Activar Demo" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "Activar Demo" }));
  await screen.findByRole("region", { name: "Revisar y confirmar" });
  expect(port.prepareRemoval.mock.calls[0].slice(0, 3)).toEqual(["a", "enable_plugin", "demo"]);
  fireEvent.change(screen.getByLabelText("Escribe la confirmación"), { target: { value: "enable_plugin demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirmar operación" }));
  expect(await screen.findByText("Activacion aprobada; reinicia la app")).toBeTruthy();
});
