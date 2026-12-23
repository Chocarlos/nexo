import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, ProjectCloudPolicy } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { CloudPolicySection } from "./CloudPolicySection";
import { SettingsScreen } from "../screens/SettingsScreen";

const listeners = new Set<(event: BridgeEvent) => void>();
const request = vi.fn((_conversation: string, _kind: string, _args: Record<string, unknown>, id: string) => id);
const projectId = "a".repeat(24);
const inherited: ProjectCloudPolicy = { project_id: projectId, available: true, enabled: false, configured: false, inherits_global: true, consent_version: null, current_consent_version: "2026-07-17.v1", accepted_at: null, updated_at: null, requires_reconsent: false, reason: null };
const summary = (id: string, project = projectId): ConversationSummary => ({ conversation_id: id, title: id, project_id: project, primary_working_directory: `/repo-${project}`, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
function emit(event: BridgeEvent) { act(() => { useNexoStore.getState().applyEvent(event); for (const receive of listeners) receive(event); }); }
function reply(index: number, policy: ProjectCloudPolicy, foreignId?: string) { const [conversation, , , id] = request.mock.calls[index]; emit({ type: "cloud.policy.changed", id: foreignId ?? id, conversation_id: conversation, policy }); }
async function load(policy = inherited) { await waitFor(() => expect(request).toHaveBeenCalledTimes(1)); reply(0, policy); await screen.findByRole("status"); }

beforeEach(() => {
  setLanguage("es"); listeners.clear(); request.mockClear();
  useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, turnInFlight: false, sendPending: false, messages: [], capabilities: { features: { project_cloud_policy: 1 } } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a"), summary("b", "b".repeat(24))] });
  (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = { requestCloudPolicy: request as never, onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {} };
});
afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

const challenge = (token: string) => ({ approval_id: "hgrant_" + "a".repeat(32), confirmation_token: token });

async function prepareConsent() {
  fireEvent.click(screen.getByRole("button", { name: "Revisar consentimiento" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  reply(1, { ...inherited, confirmation: challenge("permitir nube") });
  return screen.findByRole("alertdialog");
}

async function enterConsent(token: string) {
  const dialog = await screen.findByRole("alertdialog");
  const entry = dialog.querySelector("input")!;
  expect(entry.value).toBe("");
  fireEvent.change(entry, { target: { value: token } });
  fireEvent.keyDown(entry, { key: "Enter" });
}

it("requires explicit scoped consent and waits for the confirmed save", async () => {
  render(<CloudPolicySection />); await load();
  expect(request.mock.calls[0].slice(0, 3)).toEqual(["a", "cloud.policy.get", { project_id: projectId }]);
  const dialog = await prepareConsent();
  expect(dialog.textContent).toContain("mensajes, contexto del proyecto y adjuntos");
  expect(dialog.textContent).toContain(inherited.current_consent_version);
  const fields = { enabled: true, consent_version: inherited.current_consent_version, project_id: projectId };
  expect(request.mock.calls[1].slice(0, 3)).toEqual(["a", "cloud.policy.set", { ...fields, prepare: true }]);
  await enterConsent("permitir nube");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(request.mock.calls[2][2]).toEqual({ ...fields, ...challenge("permitir nube") });
  const allowed = { ...inherited, enabled: true, configured: true, inherits_global: false, consent_version: inherited.current_consent_version, accepted_at: "2026-10-19T00:00:00Z" };
  reply(2, allowed, "foreign");
  expect(screen.getByRole("status").textContent).toContain("hereda");
  reply(2, allowed);
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("permite nube"));
  fireEvent.click(screen.getByRole("button", { name: "Bloquear nube" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  expect(request.mock.calls[3][2]).toEqual({ ...fields, enabled: false, prepare: true });
  reply(3, { ...allowed, confirmation: challenge("revocar nube") });
  await enterConsent("revocar nube");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(5));
  reply(4, { ...allowed, enabled: false });
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("bloqueada"));
});

it("cancel does not grant project permission", async () => {
  render(<CloudPolicySection />); await load();
  await prepareConsent();
  fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
  expect(request).toHaveBeenCalledTimes(2);
});

it.each(["busy", "error"] as const)("preserves confirmed policy and chat on %s", async (type) => {
  render(<CloudPolicySection />); await load();
  fireEvent.click(screen.getByRole("button", { name: "Bloquear nube" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  act(() => { const s = useNexoStore.getState(); useNexoStore.setState({ turnInFlight: true, sendPending: true, conversationsById: { ...s.conversationsById, a: { ...s.conversationsById.a, turnInFlight: true, sendPending: true } } }); });
  const id = request.mock.calls[1][3];
  emit(type === "busy" ? { type, id, conversation_id: "a" } : { type, id, conversation_id: "a", message: "controlled failure" });
  await screen.findByRole("alert"); expect(screen.getByRole("status").textContent).toContain("hereda");
  expect(useNexoStore.getState().turnInFlight).toBe(true); expect(useNexoStore.getState().sendPending).toBe(true);
  expect(useNexoStore.getState().messages).toHaveLength(0);
});

it("discards old-project results and closes consent when changing conversation", async () => {
  const { unmount } = render(<CloudPolicySection />); await load();
  await prepareConsent();
  act(() => useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "b", conversations: [summary("a"), summary("b", "b".repeat(24))] }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  reply(0, { ...inherited, enabled: true, configured: true, inherits_global: false });
  expect(screen.queryByRole("status")).toBeNull();
  reply(2, { ...inherited, project_id: "b".repeat(24) });
  await screen.findByRole("status"); expect(screen.queryByRole("alertdialog")).toBeNull();
  unmount(); expect(listeners.size).toBe(0);
});

it("shows unavailable and unprojected states without permission controls", async () => {
  useNexoStore.setState({ capabilities: { features: {} } as never });
  const { unmount } = render(<CloudPolicySection />);
  expect(screen.getByText("Este runtime no permite gestionar la política de nube desde Desktop.")).toBeTruthy(); expect(request).not.toHaveBeenCalled();
  unmount(); useNexoStore.setState({ capabilities: { features: { project_cloud_policy: 1 } } as never });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [{ ...summary("a"), project_id: null, primary_working_directory: null }] });
  render(<CloudPolicySection />); await load({ ...inherited, available: false, project_id: null });
  expect(screen.queryByRole("button", { name: "Revisar consentimiento" })).toBeNull();
});

it("uses the actual Cloud and privacy Settings entry", async () => {
  render(<SettingsScreen />); fireEvent.click(screen.getByRole("button", { name: "Nube y privacidad" }));
  await load(); expect(screen.getByRole("status").textContent).toContain("hereda");
});

it("does not carry an open consent across a project change in the same conversation", async () => {
  render(<CloudPolicySection />); await load();
  await prepareConsent();
  act(() => useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a", "b".repeat(24))] }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(request.mock.calls[2].slice(0, 3)).toEqual(["a", "cloud.policy.get", { project_id: "b".repeat(24) }]);
  reply(2, { ...inherited, project_id: "b".repeat(24) });
  await screen.findByRole("status");
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(request.mock.calls.every((call) => call[1] === "cloud.policy.get" || call[2].prepare === true)).toBe(true);
});
