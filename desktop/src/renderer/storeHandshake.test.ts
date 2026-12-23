import { beforeEach, describe, expect, it } from "vitest";
import type { BridgeEvent } from "../shared/protocol";
import { CONTRACT_NAME, CORE_EVENT_TYPES, EVENT_TYPES, PROTOCOL_VERSION, REQUEST_TYPES } from "../shared/protocol";
import { useNexoStore } from "./store";

function ready(capabilities: Record<string, unknown>): BridgeEvent {
  return { type: "ready", contract: CONTRACT_NAME, protocol: PROTOCOL_VERSION, capabilities } as BridgeEvent;
}

describe("handshake del bridge", () => {
  beforeEach(() => useNexoStore.setState({ protocolOk: null }));

  it("acepta capacidades en la raiz (0.5)", () => {
    useNexoStore.getState().applyEvent(ready({ streaming: true, network: false, processing: "threaded_cancelable", requests: [...REQUEST_TYPES], events: [...EVENT_TYPES] }));
    expect(useNexoStore.getState().protocolOk).toBe(true);
  });

  it("acepta el bloque core con features (0.7)", () => {
    useNexoStore.getState().applyEvent(ready({ streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...EVENT_TYPES] }, features: { approvals: 1 } }));
    expect(useNexoStore.getState().protocolOk).toBe(true);
  });

  it("acepta el core real sin eventos opcionales ni features", () => {
    useNexoStore.getState().applyEvent(ready({ streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...CORE_EVENT_TYPES] }, features: {} }));
    expect(useNexoStore.getState().protocolOk).toBe(true);
  });

  it("rechaza un core incompleto", () => {
    useNexoStore.getState().applyEvent(ready({ streaming: true, network: false, processing: "threaded_cancelable", core: { requests: ["chat"], events: [...EVENT_TYPES] } }));
    expect(useNexoStore.getState().protocolOk).toBe(false);
  });
});
