import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../i18n";
import { PROTOCOL_VERSION } from "../../shared/protocol";
import { useNexoStore } from "../store";
import {
  ACCOUNT_DOC_FILES,
  AccountScreen,
  LICENSE_CLEAR_TOKEN,
  type AccountLicenseSnapshot,
} from "./AccountScreen";

// Raiz del repositorio: los tests se ejecutan desde desktop/.
const REPO_ROOT = resolve(process.cwd(), "..");

function setClipboard(writeText: unknown) {
  Object.defineProperty(navigator, "clipboard", { value: writeText ? { writeText } : undefined, configurable: true });
}

describe("AccountScreen", () => {
  beforeEach(() => {
    useNexoStore.setState({ sidecarState: "ready" });
  });

  afterEach(() => {
    cleanup();
    setClipboard(undefined);
    setLanguage("es");
  });

  it("sin snapshot no afirma edición ni estado de licencia", () => {
    render(<AccountScreen />);

    expect(screen.getByRole("heading", { name: "Cuenta y licencia", level: 1 })).toBeTruthy();
    const kpis = screen.getByRole("region", { name: "Resumen de cuenta y licencia" });
    // Edicion efectiva y estado: no disponibles (Desktop no sabe si hay licencia importada).
    expect(within(kpis).getAllByText("No disponible todavía")).toHaveLength(2);
    expect(within(kpis).queryByText(/free/i)).toBeNull();
    expect(screen.getByText("No se pudo leer el estado de la licencia")).toBeTruthy();
    expect(screen.queryByText("La aplicación aún no lee tu licencia")).toBeNull();
  });

  it("mientras el motor responde muestra una lectura en curso y no el aviso de licencia no disponible", () => {
    render(<AccountScreen loading />);
    const kpis = screen.getByRole("region", { name: "Resumen de cuenta y licencia" });
    expect(within(kpis).getAllByText("Leyendo…")).toHaveLength(2);
    expect(screen.getByRole("status").textContent).toContain("Leyendo el estado de la licencia…");
    expect(screen.queryByText("No se pudo leer el estado de la licencia")).toBeNull();
  });

  it("ningún texto vuelve a decir que el protocolo no expone la licencia, ni en español ni en inglés", () => {
    const stale = /aún no lee tu licencia|todavía no expone|Hueco del protocolo|does not read your license|does not expose license|Protocol gap/iu;
    const spanish = render(<AccountScreen />);
    expect(spanish.container.textContent ?? "").not.toMatch(stale);
    cleanup();
    setLanguage("en");
    const english = render(<AccountScreen />);
    expect(screen.getByText("The license state could not be read")).toBeTruthy();
    expect(english.container.textContent ?? "").not.toMatch(stale);
  });

  it("el modo de aplicación por defecto se describe según la llave empaquetada, no como «solo informativo»", () => {
    const { container } = render(<AccountScreen />);
    const text = container.textContent ?? "";
    expect(text).toContain("por defecto en las compilaciones que incluyen una llave pública de licencias");
    expect(text).not.toContain("por defecto es solo informativo");
  });

  it("no inventa usuarios, planes, precios ni fechas, ni afirma un modelo de negocio no publicado", () => {
    const { container } = render(<AccountScreen />);
    const text = container.textContent ?? "";

    expect(text).not.toMatch(/Carlos|Pro Plan|\$|€|Suscripción activa|\b20\d\d-\d\d-\d\d\b/);
    expect(text).not.toMatch(/open core/i);
    expect(text).not.toMatch(/MIT|Apache/);
    expect(text).not.toMatch(/sidecar|Ola 3/i);
  });

  it("no incluye enlaces de red", () => {
    const { container } = render(<AccountScreen />);
    for (const anchor of container.querySelectorAll("a")) {
      expect(anchor.getAttribute("href") ?? "").not.toMatch(/^https?:/);
    }
  });

  it("los comandos de licencia son los del runtime, incluido el token real de clear", () => {
    const licensing = readFileSync(resolve(REPO_ROOT, "nexo/licensing.py"), "utf-8");
    expect(licensing).toContain(`CLEAR_LICENSE_TOKEN = "${LICENSE_CLEAR_TOKEN}"`);
    const commands = readFileSync(resolve(REPO_ROOT, "nexo/commands/license_commands.py"), "utf-8");
    for (const action of ["status", "activation", "import", "clear"]) {
      expect(commands).toContain(`"${action}"`);
    }

    render(<AccountScreen />);
    expect(screen.getByText("/license status")).toBeTruthy();
    expect(screen.getByText("/license activation")).toBeTruthy();
    expect(screen.getByText("/license import <ruta-al-archivo-json>")).toBeTruthy();
    expect(screen.getByText(`/license clear ${LICENSE_CLEAR_TOKEN}`)).toBeTruthy();
  });

  it("copia un comando y lo anuncia", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard(writeText);
    render(<AccountScreen />);

    fireEvent.click(screen.getByRole("button", { name: "Copiar comando: /license status" }));
    expect(writeText).toHaveBeenCalledWith("/license status");
    expect(await screen.findByText("Copiado al portapapeles: /license status")).toBeTruthy();
  });

  it("sin API de portapapeles no anuncia una copia que no ocurrió", async () => {
    setClipboard(undefined);
    render(<AccountScreen />);

    fireEvent.click(screen.getByRole("button", { name: "Copiar comando: /license status" }));
    expect(await screen.findByText("No se pudo copiar al portapapeles")).toBeTruthy();
    expect(screen.queryByText(/Copiado al portapapeles/)).toBeNull();
  });

  it("gestiona el rechazo del portapapeles", async () => {
    setClipboard(vi.fn().mockRejectedValue(new Error("Permiso denegado")));
    render(<AccountScreen />);

    fireEvent.click(screen.getByRole("button", { name: "Copiar comando: /license status" }));
    expect(await screen.findByText("No se pudo copiar al portapapeles")).toBeTruthy();
  });

  it("las rutas de documentación existen en el repositorio", () => {
    render(<AccountScreen />);
    for (const doc of ACCOUNT_DOC_FILES) {
      expect(screen.getByText(doc.path)).toBeTruthy();
      expect(existsSync(resolve(REPO_ROOT, doc.path))).toBe(true);
    }
  });

  it("con snapshot muestra sus datos y no rellena campos ausentes", () => {
    const snapshot: AccountLicenseSnapshot = {
      status: "active",
      edition: "professional",
      licenseId: "lic_test_12345",
      expiresAt: "2027-07-03T00:00:00Z",
      enforcementMode: "enforced",
    };
    render(<AccountScreen snapshot={snapshot} />);

    expect(screen.getByText("lic_test_12345")).toBeTruthy();
    expect(screen.getByText("2027-07-03T00:00:00Z")).toBeTruthy();
    expect(screen.getByText("enforced")).toBeTruthy();
    // licenseType ausente: no se inventa "free".
    expect(screen.queryByText("free")).toBeNull();
    expect(screen.getAllByText("Sin dato").length).toBeGreaterThan(0);
  });

  it("muestra el aviso de degradación", () => {
    render(<AccountScreen snapshot={{ status: "expired", edition: "professional", effectiveEdition: "free", degradedToFree: true }} />);
    expect(screen.getByText(/se ha degradado a Free/)).toBeTruthy();
  });

  it("muestra el protocolo esperado y el estado del motor traducido", () => {
    useNexoStore.setState({ sidecarState: "starting" });
    render(<AccountScreen />);

    expect(screen.getByText(`nexo.desktop_bridge ${PROTOCOL_VERSION}`)).toBeTruthy();
    expect(screen.getByText("Iniciando…")).toBeTruthy();
    expect(screen.queryByText("starting")).toBeNull();
  });
});
