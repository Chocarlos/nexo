// Apoyos de test de screens/ (solo los importan los *.test.tsx).
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import type { NexoBridgeApi } from "../bridge";
import type { ModelTarget } from "../../shared/protocol";

/** El area `models` ya esta registrada en i18n/index.ts; jsdom informa en-US, asi que se fija es. */
export function registerModelsText(): void {
  setLanguage("es");
}

export function model(overrides: Partial<ModelTarget> & Pick<ModelTarget, "target_id">): ModelTarget {
  return {
    provider: "ollama",
    model: overrides.target_id,
    display_name: overrides.target_id,
    origin: "configured",
    scope: "local",
    ready: true,
    capabilities: [],
    ...overrides,
  };
}

/** Estado limpio: sin conversaciones, motor listo, sin credenciales. */
export function resetStore(): void {
  useNexoStore.setState({
    sidecarState: "ready", sidecarReason: null, protocolOk: true, protocolReported: null,
    activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {},
    messages: [], turnInFlight: false, sendPending: false, activeTurnId: null, pendingApproval: null,
    models: [], commands: [], credentials: [], credentialError: null, workspace: null, toasts: [], catalogHydrated: false,
  });
}

/** Crea la conversacion `a` activa con el catalogo de modelos dado (via eventos reales del store). */
export function seedConversation(models: ModelTarget[], modelTargetId = "auto"): void {
  const apply = useNexoStore.getState().applyEvent;
  apply({
    type: "conversation.catalog",
    active_conversation_id: "a",
    conversations: [{
      conversation_id: "a", title: "A", project_id: null, primary_working_directory: null,
      permission_mode: "ask", reasoning_effort: "medium", model_target_id: modelTargetId,
      runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01",
      archived_at: null,
    }],
  });
  apply({ type: "model.catalog", conversation_id: "a", models });
  apply({ type: "conversation.history", conversation_id: "a", messages: [] });
}

export function installBridge(partial: Partial<NexoBridgeApi>): void {
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = partial;
}

export function removeBridge(): void {
  delete (window as unknown as { nexo?: NexoBridgeApi }).nexo;
}
