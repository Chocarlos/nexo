import { describe, expect, it } from "vitest";
// Contrato de fuente unica generado desde Python (python -m nexo.bridge.contract_export --write).
import contract from "../../../docs/contracts/desktop-bridge.contract.json";
import { CLOUD_DATA_CATEGORIES, CLOUD_ROUTING_STATUSES, TURN_MODES, isTurnMode, isTurnModeControl } from "./protocol";
import { CONTRACT_NAME, CORE_EVENT_TYPES, EVENT_TYPES, FEATURE_REQUEST_TYPES, MISSION_MODES, TURN_LAYER_CODES, MODEL_BLOCKER_CLOUD_LICENSE, MAX_ATTACHMENT_IDS, MAX_PARALLELISM, PROTOCOL_VERSION, REQUEST_TYPES, isMissionMode, isReasoningEffort, isRuntimeStatus, isTurnLayerCode, type AttachmentProgress, type AttachmentRef, type BridgeRequest, type ConversationSummary, type ModelTarget, type PublicCommandDescriptor } from "./protocol";

describe(`contrato desktop ${contract.protocol_version}`, () => {
  it("los enfoques originales y sus controles coinciden con Python", () => {
    expect([...TURN_MODES]).toEqual(contract.enums.response_modes);
    expect([...CLOUD_DATA_CATEGORIES]).toEqual(contract.enums.cloud_data_categories);
    expect([...CLOUD_ROUTING_STATUSES]).toEqual(contract.enums.cloud_routing_statuses);
    for (const control of contract.enums.response_mode_controls) expect(isTurnModeControl(control)).toBe(true);
    expect(isTurnMode("revision")).toBe(true);
    expect(isTurnMode("PLAN")).toBe(false);
    expect(isTurnModeControl(true)).toBe(false);
  });
  it("declara version y estados separados", () => {
    expect(PROTOCOL_VERSION).toBe(contract.protocol_version);
    expect(isRuntimeStatus("queued")).toBe(true);
    expect(isRuntimeStatus("cancelled")).toBe(false);
    expect(isReasoningEffort("xhigh")).toBe(true);
    expect(isReasoningEffort("turbo")).toBe(false);
  });

  it("espeja el contrato JSON generado desde Python", () => {
    expect(CONTRACT_NAME).toBe(contract.contract);
    expect(PROTOCOL_VERSION).toBe(contract.protocol_version);
    expect([...REQUEST_TYPES, ...FEATURE_REQUEST_TYPES].sort()).toEqual(contract.request_types);
    expect([...EVENT_TYPES].sort()).toEqual(contract.event_types);
    expect(MAX_ATTACHMENT_IDS).toBe(contract.limits.max_attachment_ids);
    expect(MAX_PARALLELISM).toBe(contract.limits.max_parallelism);
    expect(contract.ready_capabilities.fields).toEqual(["core", "features", "network", "processing", "streaming"]);
    expect(contract.ready_capabilities.core_fields).toEqual(["events", "requests"]);
    expect(contract.enums.runtime_statuses.every(isRuntimeStatus)).toBe(true);
  });

  it("MissionMode y las features anunciadas salen del contrato JSON", () => {
    expect([...MISSION_MODES]).toEqual(contract.enums.mission_modes);
    expect(isMissionMode("PLAN")).toBe(true);
    expect(isMissionMode("plan")).toBe(false);
    expect(contract.ready_capabilities.announced_features).toEqual({ mission_mode: 1, mission_mode_limits: 1, turn_details: 1, turn_outcome: 1, turn_routing: 1 });
  });

  it("los codes de capa salen del contrato JSON", () => {
    expect([...TURN_LAYER_CODES]).toEqual(contract.enums.turn_layer_codes);
    expect(isTurnLayerCode("plan")).toBe(true);
    expect(isTurnLayerCode("futuro")).toBe(false);
    expect(contract.enums.model_blocker_codes).toEqual([MODEL_BLOCKER_CLOUD_LICENSE]);
  });

  it("publica ready con core versionado y features consultables", () => {
    const ready = { type: "ready" as const, contract: CONTRACT_NAME, protocol: PROTOCOL_VERSION, capabilities: { streaming: true as const, network: false as const, processing: "threaded_cancelable" as const, core: { requests: [...REQUEST_TYPES], events: [...CORE_EVENT_TYPES] }, features: { mission: 1, experimental: 2 } } };
    expect(ready.capabilities.core.requests).toEqual([...REQUEST_TYPES]);
    expect(ready.capabilities.features.mission).toBe(1);
    expect(EVENT_TYPES).toContain("turn.outcome");
  });

  it("fija shapes wire snake_case y delete reforzado", () => {
    const summary: ConversationSummary = { conversation_id: "c", title: "C", project_id: null, primary_working_directory: null, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "now", updated_at: "later", archived_at: null };
    const request: BridgeRequest = { type: "conversation.delete", conversation_id: "c", confirmation: "borrar c", expected_updated_at: summary.updated_at };
    const model: BridgeRequest = { type: "model.set", conversation_id: "c", model_id: "auto" };
    expect(request).toEqual(expect.objectContaining({ expected_updated_at: "later" }));
    expect(model).not.toHaveProperty("model_alias");
    expect(new Set(REQUEST_TYPES).size).toBe(REQUEST_TYPES.length); expect(new Set(EVENT_TYPES).size).toBe(EVENT_TYPES.length);
    expect(EVENT_TYPES).toContain("attachment.staged"); expect(EVENT_TYPES).toContain("conversation.changed");
    expect(REQUEST_TYPES).toContain("attachment.extraction"); expect(REQUEST_TYPES).toContain("credentials.set"); expect(EVENT_TYPES).toContain("credentials.catalog"); expect(EVENT_TYPES).toContain("status");
    expect(EVENT_TYPES).not.toContain("attachment.result" as never);
  });

  it("tipa DTOs publicos cerrados y progreso batch sin rutas", () => {
    const attachment: AttachmentRef = { attachment_id: "a", conversation_id: "c", display_name: "a.bin", mime_type: "application/octet-stream", size_bytes: 1, sha256: "aa", source: "clipboard", extraction_status: "ready", created_at: "now" };
    const model: ModelTarget = { target_id: "ollama:x/y", provider: "ollama", model: "x/y", display_name: "X", origin: "discovered", scope: "local", ready: true, capabilities: ["tools"] };
    const command: PublicCommandDescriptor = { name: "open", description: "Abre", usage: "/open <id>", arguments: ["id"], keywords: ["archivo"], available: true };
    const progress: AttachmentProgress = { item_index: 1, item_count: 2, completed_bytes: 4, total_bytes: 8, status: "extracting" };
    expect({ attachment, model, command, progress }).not.toHaveProperty("source_path");
    expect(command.arguments).toEqual(["id"]);
  });
});
