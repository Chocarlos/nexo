import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { i18n } from "../i18n";
import { useNexoStore } from "../store";
import { SidecarBanner } from "./SidecarBanner";

afterEach(() => {
  cleanup();
  void i18n.changeLanguage("es");
  useNexoStore.setState({ sidecarState: "starting", sidecarReason: null, protocolOk: null, protocolReported: null });
});

describe("SidecarBanner", () => {
  it("no se muestra con el sidecar listo y protocolo correcto", () => {
    useNexoStore.setState({ sidecarState: "ready", sidecarReason: null, protocolOk: true });
    const { container } = render(<SidecarBanner />);
    expect(container.firstChild).toBeNull();
  });

  it("muestra la causa real de la caida como alerta", () => {
    useNexoStore.setState({ sidecarState: "down", sidecarReason: "  exit code 3:\n  puerto ocupado ", protocolOk: null });
    render(<SidecarBanner />);
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("Sidecar caído: exit code 3: puerto ocupado");
  });

  it("al reconectar anuncia el estado y la ultima causa", () => {
    useNexoStore.setState({ sidecarState: "reconnecting", sidecarReason: "socket cerrado", protocolOk: null });
    render(<SidecarBanner />);
    expect(screen.getByRole("status").textContent).toContain("Última causa: socket cerrado");
  });

  it("el drift de protocolo gana aunque el sidecar este listo, en ingles", async () => {
    await i18n.changeLanguage("en");
    useNexoStore.setState({ sidecarState: "ready", protocolOk: false, protocolReported: "9.9" });
    render(<SidecarBanner />);
    expect(screen.getByRole("alert").textContent).toContain("Incompatible protocol version (sidecar 9.9)");
  });
});
