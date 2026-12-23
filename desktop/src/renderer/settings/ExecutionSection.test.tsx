import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { ExecutionSection } from "./ExecutionSection";
import "../i18n";

const runTool = vi.fn();
const setParallelism = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { runTool, setParallelism };
  useNexoStore.setState({ activeConversationId: null, conversationsById: {}, parallelism: 3, protocolOk: true });
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

describe("ExecutionSection", () => {
  it("muestra el paralelismo confirmado sin cambiarlo de forma optimista", () => {
    render(<ExecutionSection />);
    expect(screen.getByRole("button", { name: "3" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "5" }));
    expect(setParallelism).toHaveBeenCalledWith(5);
    expect(screen.getByRole("button", { name: "3" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: "5" }).getAttribute("aria-pressed")).toBe("false");
  });

  it("no presenta un límite como confirmado antes del handshake del runtime", () => {
    useNexoStore.setState({ protocolOk: null, parallelism: 1 });
    render(<ExecutionSection />);
    expect(screen.queryByRole("button", { name: "1" })).toBeNull();
    expect(screen.getByText(/No disponible todavía/)).toBeTruthy();
  });

  it("mantiene estados honestos sin conversación y documenta solo variables reales", () => {
    render(<ExecutionSection />);
    expect(screen.getByText("Abre una conversación para consultar los volúmenes.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Consultar volúmenes" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("NEXO_RISK_PROFILE")).toBeTruthy();
    expect(screen.getByText("NEXO_GRAPH_SUBGRAPH_EXPORT_CAP")).toBeTruthy();
    expect(screen.queryByText(/CHATBOT_/)).toBeNull();
  });

  it("invoca list_roots con la conversación activa y presenta el evento real", () => {
    useNexoStore.setState({
      activeConversationId: "conv-a",
      conversationsById: { "conv-a": { activities: [] } as never },
    });
    const view = render(<ExecutionSection />);
    fireEvent.click(screen.getByRole("button", { name: "Consultar volúmenes" }));
    expect(runTool).toHaveBeenCalledWith("conv-a", "list_roots", {});
    act(() => useNexoStore.setState({ conversationsById: { "conv-a": { activities: [{ id: "activity-1", kind: "tool.result:list_roots", createdAt: 0, payload: { status: "ok", artifacts: { roots: [{ label: "Unidad C:", kind: "fixed", available: true }] } } }] } as never } }));
    view.rerender(<ExecutionSection />);
    expect(screen.getByText("Unidad C: · fixed · disponible")).toBeTruthy();
  });
});
