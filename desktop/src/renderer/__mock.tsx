// Preview VISUAL del renderer sin Electron ni sidecar. Monta <App/> con un
// window.nexo FALSO y conduce el store con datos de demo. Sirvelo con
//   npm run dev:renderer   ->   http://localhost:5173/mock.html
// Helpers en window.__demo para recorrer estados (approval, error, reconnecting).
// NO forma parte del build de produccion (index.html es el unico entry).
// CSS global primero (mismo orden que main.tsx; ver design/cssOrder.test.ts).
import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import "./design/theme.css";
import "./design/nexo.css";
import { createRoot } from "react-dom/client";

import type { BridgeEvent, ConversationSummary } from "../shared/protocol";
import { EVENT_TYPES, PROTOCOL_VERSION, REQUEST_TYPES } from "../shared/protocol";
import App from "./App";
import { useNexoStore } from "./store";
import { useMissionStore } from "./mission/missionModel";
import { useUiStore } from "./uiStore";

type Handler = (x: unknown) => void;
const handlers = new Set<Handler>();
interface DemoArtifact { phase: string; depth: string; extractor: string; preview: string; warnings: string[]; provenance: { source: string; mime_type: string; size_bytes: number }; degraded_reason: null; revision: number; corrected_at: string | null }
const demoArtifacts = new Map<string, DemoArtifact>();
const demoExtraction = (conversation_id: string, attachment_id: string, id: string, artifact: DemoArtifact): BridgeEvent => ({
  type: "attachment.extraction.result", id, conversation_id, attachment_id,
  extraction: { status: "extracted", text: artifact.preview.slice(0, 4000), display_name: "notas-reunion.txt", mime_type: "text/plain", size_bytes: artifact.provenance.size_bytes, extractor: "text", degraded: false, degraded_reason: "", warnings: [], artifact },
} as unknown as BridgeEvent);
const emit = (event: BridgeEvent): void => { for (const handler of [...handlers]) handler(event); };
const noop = (): void => {};
// Sin sidecar: renombrar, archivar, restaurar y borrar responden como el bridge real (nexo/bridge/multiplexer.py),
// con sus mismas reglas: confirmacion exacta y updated_at vigente (solo si la conversacion esta quieta). Borrar acepta
// tambien la abierta y la que trabaja: el motor detiene su trabajo y pasa la activa a la mas reciente de las demas.
const summaryOf = (id: string): ConversationSummary | undefined => useNexoStore.getState().conversationsById[id]?.summary;
const lifecycle = (id: string, change: "rename" | "archive" | "restore", patch: Partial<ConversationSummary>): void => {
  const current = summaryOf(id);
  if (!current) return;
  setTimeout(() => emit({ type: "conversation.changed", conversation_id: id, change, conversation: { ...current, ...patch, updated_at: new Date().toISOString() } }), 80);
};
const refuse = (id: string, message: string): void => emit({ type: "error", conversation_id: id, message } as BridgeEvent);
const removeConversation = (id: string, confirmation: string, expectedUpdatedAt: string): void => {
  const current = summaryOf(id);
  if (!current) return;
  if (confirmation !== `borrar ${id}`) return refuse(id, `confirmation debe ser exactamente: borrar ${id}`);
  const working = current.runtime_status === "running" || current.runtime_status === "queued" || current.runtime_status === "awaiting_approval";
  // Con trabajo en curso updated_at se mueve solo: el token del cliente solo se compara con la conversacion quieta.
  if (!working && expectedUpdatedAt !== current.updated_at) return refuse(id, "conversation.delete: la conversacion cambio");
  const state = useNexoStore.getState();
  const others = Object.values(state.conversationsById).map((item) => item.summary).filter((item) => item.conversation_id !== id && item.archived_at === null);
  const successor = state.activeConversationId === id
    ? others.sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0]
    : undefined;
  // Como el bridge: si era la unica, crea una vacia en la que aterrizar.
  const landing = successor ?? (state.activeConversationId === id ? { ...current, conversation_id: `demo-${Date.now().toString(36)}`, title: "Nueva conversación", runtime_status: "idle" as const, queued_position: null, archived_at: null, updated_at: new Date().toISOString() } : undefined);
  setTimeout(() => {
    emit({ type: "conversation.deleted", conversation_id: id, deleted_conversation_id: id });
    if (landing) emit({ type: "conversation.changed", conversation_id: landing.conversation_id, change: successor ? "active" : "created", conversation: landing });
  }, 80);
};
(window as unknown as { nexo: unknown }).nexo = {
  sendChat: noop,
  approve: noop,
  reject: noop,
  cancel: noop,
  requestStatus: noop,
  listConversations: noop,
  createConversation: () => {
    const now = new Date().toISOString();
    const id = `demo-draft-${crypto.randomUUID()}`;
    setTimeout(() => {
      const conversation: ConversationSummary = {
        conversation_id: id, title: "Nueva conversación", project_id: null, primary_working_directory: null,
        permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
        queued_position: null, created_at: now, updated_at: now, archived_at: null,
      };
      emit({ type: "conversation.changed", conversation_id: id, change: "created", conversation });
      emit({ type: "conversation.changed", conversation_id: id, change: "active", conversation });
      emit({ type: "conversation.history", conversation_id: id, messages: [] });
    }, 0);
  },
  activateConversation: noop,
  requestConversation: noop,
  renameConversation: (id: string, title: string) => lifecycle(id, "rename", { title }),
  archiveConversation: (id: string) => lifecycle(id, "archive", { archived_at: new Date().toISOString() }),
  restoreConversation: (id: string) => lifecycle(id, "restore", { archived_at: null }),
  deleteConversation: removeConversation,
  listModels: noop,
  setModel: noop,
  setEffort: noop,
  listCommands: noop,
  listCredentials: noop,
  setCredential: noop,
  deleteCredential: noop,
  setChromeTheme: noop,
  setParallelism: noop,
  removeAttachment: noop,
  cancelAttachment: noop,
  getAttachmentThumbnail: async () => ({ mime_type: "image/png", width: 1, height: 1, data_base64: "AA==" }),
  openAttachment: noop,
  revealAttachment: noop,
  requestAttachmentExtraction: noop,
  // Demo de la feature attachment_extraction_edit (ver __demo.attachment): comparacion de revision y rechazo de rutas.
  requestAttachmentExtractionUpdate: (conversationId: string, attachmentId: string, preview: string, expectedRevision: number, requestId?: string) => {
    const id = requestId ?? "desktop-extraction-update-demo";
    setTimeout(() => {
      const current = demoArtifacts.get(attachmentId);
      if (!current || expectedRevision !== current.revision) { emit({ type: "error", id, conversation_id: conversationId, message: "attachment.extraction.update: La extraccion cambio", code: "extraction_update_conflict" } as BridgeEvent); return; }
      if (/(^|\s)\/\S+|[A-Za-z]:[\\/]/.test(preview)) { emit({ type: "error", id, conversation_id: conversationId, message: "attachment.extraction.update: ruta", code: "extraction_update_rejected_path" } as BridgeEvent); return; }
      const next = { ...current, preview, revision: current.revision + 1, corrected_at: new Date().toISOString().replace(/\.\d+Z$/, "Z") };
      demoArtifacts.set(attachmentId, next);
      emit(demoExtraction(conversationId, attachmentId, id, next));
    }, 350);
    return id;
  },
  setPermission: noop,
  addWorkingDirectory: noop,
  openAsProject: noop,
  runTool: noop,
  cancelSearch: noop,
  onEvent: (handler: Handler) => { handlers.add(handler); return () => { handlers.delete(handler); }; },
  onSidecarState: (_h: Handler) => noop,
  pickWorkspace: async () => null,
  getWorkspace: async () => "C:\\Users\\demo\\nexo-workspace",
  pickDirectory: async () => null,
  stagePickedFiles: async () => [],
  stageDroppedFiles: async () => [],
  stageClipboardImage: async () => [],
};

const store = useNexoStore;
const drive = (e: BridgeEvent): void => store.getState().applyEvent(e);

let container = document.getElementById("root");
if (!container) {
  container = document.createElement("div");
  container.id = "root";
  document.body.appendChild(container);
}
createRoot(container).render(<App />);

// --- Escena de demo: sidecar listo + una conversacion con markdown/code/diff ---
store.getState().setSidecarState("ready");
drive({ type: "ready", contract: "nexo.desktop_bridge", protocol: PROTOCOL_VERSION, capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...EVENT_TYPES] }, features: {} } });
const ago = (minutes: number): string => new Date(Date.now() - minutes * 60_000).toISOString();
const conv = (conversation_id: string, title: string, minutes: number, runtime_status: "idle" | "running" | "awaiting_approval" | "queued" | "failed" | "interrupted", project_id: string | null = "Nexo", archived = false) => ({
  conversation_id, title, project_id, primary_working_directory: project_id ? "C:\\Users\\demo\\" + project_id.toLowerCase() : null,
  permission_mode: "ask" as const, reasoning_effort: "medium" as const, model_target_id: "qwen-local", runtime_status, queued_position: runtime_status === "queued" ? 1 : null,
  created_at: ago(minutes + 30), updated_at: ago(minutes), archived_at: archived ? ago(minutes) : null,
});
drive({ type: "conversation.catalog", conversations: [
  conv("demo", "Corregir tests inestables de la TUI", 0, "idle"),
  conv("cov", "Subir la cobertura de la CLI", 35, "running"),
  conv("pr2", "Revisar barrido de seguridad PR2", 80, "awaiting_approval"),
  conv("inbox", "Bandeja de aprobaciones del bridge", 190, "idle"),
  conv("rename", "Renombre chatbot → nexo", 60 * 26, "idle"),
  conv("e44", "Electron 44 y fuses", 60 * 27, "failed"),
  conv("pricing", "Sección de precios", 60 * 28, "idle", "landing"),
  conv("doctor", "Doctor por debajo de 10 s", 60 * 24 * 3, "interrupted"),
  conv("bridge07", "Contrato del bridge 0.7.0", 60 * 24 * 4, "idle"),
  conv("old", "Plan de abordaje Nexo 1.0", 60 * 24 * 20, "idle", "Nexo", true),
], active_conversation_id: "demo" });
drive({ type: "parallelism.changed", parallelism: 2 });
drive({ type: "model.catalog", conversation_id: "demo", models: [
  { target_id: "auto", provider: "auto", model: "auto", display_name: "Auto", origin: "configured", scope: "local", ready: true, capabilities: [] },
  { target_id: "qwen-local", provider: "ollama", model: "qwen3", display_name: "Qwen3 Coder 30B", origin: "discovered", scope: "local", ready: true, capabilities: ["tools"] },
] });
drive({ type: "commands.catalog", conversation_id: "demo", commands: [{ name: "status", description: "Ver estado del runtime", usage: "/status", arguments: [], keywords: ["estado"], available: true }] });
drive({ type: "conversation.history", conversation_id: "demo", messages: [{ role: "user", content: "Refactoriza la funcion saludo y muestrame el diff" }] });
drive({ type: "turn.start", conversation_id: "demo", turn_id: "d1" });
drive({ type: "phase", conversation_id: "demo", turn_id: "d1", stage: "interpret", message: "Interpretando tarea…", iteration: 1 });
drive({ type: "phase", conversation_id: "demo", turn_id: "d1", stage: "gather", message: "Leyendo archivos…", iteration: 1 });
drive({ type: "phase", conversation_id: "demo", turn_id: "d1", stage: "model", message: "Generando respuesta con Qwen3 Coder 30B…", iteration: 1 });
drive({ type: "phase", conversation_id: "demo", turn_id: "d1", stage: "validate", message: "Validando respuesta…", iteration: 1 });
drive({
  type: "message",
  conversation_id: "demo",
  turn_id: "d1",
  text:
    "Aqui tienes el cambio propuesto:\n\n" +
    "```python\ndef saludo(nombre: str) -> str:\n    return f\"Hola {nombre}\"\n```\n\n" +
    "Y el diff aplicado:\n\n" +
    "```diff\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n-def saludo(n):\n-    return 'Hola ' + n\n+def saludo(nombre: str) -> str:\n+    return f'Hola {nombre}'\n```\n\n" +
    "- Se anadio anotacion de tipos\n- Se uso f-string\n\nNota: revisa los tests antes de aprobar.",
});
drive({ type: "turn.end", conversation_id: "demo", turn_id: "d1", status: "ok" });
// Solo demo: reparte las fases en el tiempo para que la fila de pasos tenga duraciones legibles.
store.setState((state) => {
  const conversation = state.conversationsById.demo;
  const t0 = Date.now() - 60_000;
  const offsets = [400, 1800, 3500, 11_000];
  const messages = conversation.messages.map((m) => (m.kind === "assistant" && m.turnId === "d1"
    ? { ...m, startedAt: t0, endedAt: t0 + 12_000, phases: m.phases.map((p, i) => ({ ...p, at: t0 + offsets[i] })) }
    : m.kind === "user" ? { ...m, createdAt: t0 - 2000 } : m));
  return { messages, conversationsById: { ...state.conversationsById, demo: { ...conversation, messages } } };
});
drive({ type: "status", conversation_id: "demo", snapshot: { running_count: 0, queued_count: 0 } });
drive({ type: "runtime.status", conversation_id: "demo", status: "idle" });
// Aprobaciones pendientes de demo en otras conversaciones (alimentan la Bandeja y el riel).
drive({ type: "approval", conversation_id: "pr2", turn_id: "p1", kind: "patch", confirm_strict: false, summary: "Aplicar el parche de validación de nombres en el instalador de skills", files: ["nexo/skills/installer.py", "tests/test_skills_installer.py"], diff: [
  "--- a/nexo/skills/installer.py",
  "+++ b/nexo/skills/installer.py",
  "@@ -40,3 +40,5 @@ def _validate(name):",
  "     if not name:",
  "         raise ValueError(name)",
  "+    if name.upper() in _WINDOWS_DEVICES:",
  "+        raise ValueError(name)",
  "     return name",
  "",
].join("\n") });
drive({ type: "approval", conversation_id: "inbox", turn_id: "a1", kind: "action", confirm_strict: true, confirmation_token: "git commit", summary: "git commit -am \"fix(bridge): bandeja de aprobaciones\"" });
// Mision de demo (el runtime aun no emite este estado; solo existe en el mock).
useMissionStore.getState().upsert({
  conversationId: "cov",
  goal: "Llevar la cobertura en proceso de la CLI al 87 % o más antes de moverla a nexo/cli.py, sin reducir el margen de cobertura global.",
  status: "running",
  phase: "build",
  startedAt: new Date(Date.now() - 18 * 60_000).toISOString(),
  stepsDone: 23,
  stepLimit: 60,
  autoApproveSafe: true,
  steps: [
    { title: "Medir la cobertura en proceso de main.py", detail: "59,4 %", state: "done" },
    { title: "Identificar las funciones sin cubrir", detail: "7 funciones", state: "done" },
    { title: "Escribir tests: extras, skills, licencia y modelo", detail: "3 de 4", state: "running" },
    { title: "Mover la lógica a nexo/cli.py", state: "pending" },
    { title: "Verificar con tests focalizados", state: "pending" },
  ],
  tree: [
    { title: "Misión: subir la cobertura de la CLI", detail: "18:04", state: "running", depth: 0 },
    { title: "Planificar", detail: "12 s", state: "done", depth: 1 },
    { title: "Medir cobertura · coverage run", detail: "41 s", state: "done", depth: 1 },
    { title: "Analizar huecos de cobertura", detail: "9 s", state: "done", depth: 1 },
    { title: "Escribir tests", detail: "11 min", state: "running", depth: 1 },
    { title: "_run_extras_cli", detail: "2 min", state: "done", depth: 2 },
    { title: "_run_skills_cli · bug corregido", detail: "3 min", state: "done", depth: 2 },
    { title: "_run_license_cli", detail: "2 min", state: "done", depth: 2 },
    { title: "_run_model_setup", detail: "ahora", state: "running", depth: 2 },
    { title: "Mover la lógica a nexo/cli.py", state: "pending", depth: 1 },
    { title: "Verificar con tests focalizados", state: "pending", depth: 1 },
  ],
  approvals: { autoApproved: 4, pending: 0 },
  cloudSends: 0,
  worktree: "nexo-wt/cli-cov",
});
// ?firstrun=1: catalogo vacio e hidratado y descarte limpio para ver el asistente de primer arranque.
if (new URLSearchParams(window.location.search).has("firstrun")) {
  useUiStore.setState((state) => ({ prefs: { ...state.prefs, firstRunDismissed: false } }));
  drive({ type: "conversation.catalog", conversations: [], active_conversation_id: null });
}

// Helpers para recorrer estados desde la consola del navegador.
(window as unknown as Record<string, unknown>).__demo = {
  approval: () =>
    drive({
      type: "approval",
      conversation_id: "demo",
      turn_id: "d1",
      kind: "patch",
      confirm_strict: new URLSearchParams(window.location.search).has("strict"),
      confirmation_token: "git push",
      summary: "Aplicar patch a app.py",
      files: ["app.py", "tests/test_app.py"],
      diff: "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n-def saludo(n):\n-    return 'Hola ' + n\n+def saludo(nombre: str) -> str:\n+    return f'Hola {nombre}'\ndiff --git a/tests/test_app.py b/tests/test_app.py\n--- a/tests/test_app.py\n+++ b/tests/test_app.py\n@@ -3 +3 @@\n-assert saludo('a') == 'Hola a'\n+assert saludo(nombre='a') == 'Hola a'\n",
    }),
  streaming: () => {
    drive({ type: "turn.start", conversation_id: "demo", turn_id: "s1" });
    drive({ type: "phase", conversation_id: "demo", turn_id: "s1", stage: "interpret", message: "Interpretando tarea…", iteration: 1 });
    drive({ type: "phase", conversation_id: "demo", turn_id: "s1", stage: "model", message: "Generando respuesta con Qwen3 Coder 30B…", iteration: 1 });
    "Hola, estoy generando una respuesta token a token".split(" ").forEach((w, i) =>
      drive({ type: "token", conversation_id: "demo", turn_id: "s1", draft_seq: 0, text: (i ? " " : "") + w }),
    );
  },
  error: () => drive({ type: "error", conversation_id: "demo", turn_id: "d1", message: "Ollama no esta corriendo (Connection refused)" }),
  // Anuncia attachment_extraction_edit y deja un adjunto con su extraccion editable (revision 1).
  attachment: () => {
    drive({ type: "ready", contract: "nexo.desktop_bridge", protocol: PROTOCOL_VERSION, capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: [...REQUEST_TYPES], events: [...EVENT_TYPES] }, features: { attachment_extraction_edit: 1 } } } as unknown as BridgeEvent);
    drive({ type: "attachment.staged", conversation_id: "demo", id: "stage-demo", operation_id: "stage-demo", attachments: [{ attachment_id: "att-demo", conversation_id: "demo", display_name: "notas-reunion.txt", mime_type: "text/plain", size_bytes: 120, sha256: "b".repeat(64), source: "picker", extraction_status: "extracted", created_at: new Date().toISOString().replace(/\.\d+Z$/, "Z") }] } as unknown as BridgeEvent);
    const artifact: DemoArtifact = { phase: "ready", depth: "semantic", extractor: "text", preview: "Reunion del lunes\n- Acordamos revisar el presupuesto\n- Falta confirmar la fecha de entrega\n", warnings: [], provenance: { source: "local", mime_type: "text/plain", size_bytes: 120 }, degraded_reason: null, revision: 1, corrected_at: null };
    demoArtifacts.set("att-demo", artifact);
    drive(demoExtraction("demo", "att-demo", "desktop-attachment-demo", artifact));
  },
  reconnecting: () => store.getState().setSidecarState("reconnecting"),
  down: () => store.getState().setSidecarState("down", "python no encontrado en PATH"),
  ready: () => store.getState().setSidecarState("ready"),
  store,
};
if (new URLSearchParams(window.location.search).has("approval")) {
  ((window as unknown as Record<string, unknown>).__demo as { approval: () => void }).approval();
}
