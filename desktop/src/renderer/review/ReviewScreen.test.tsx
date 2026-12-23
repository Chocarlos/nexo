import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BridgeEvent, ConversationSummary, ReviewSnapshot } from "../../shared/protocol";
import { isReviewSnapshot } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { setLanguage } from "../i18n";
import { useNexoStore } from "../store";
import { ReviewScreen } from "./ReviewScreen";
import { RuntimeReviewScreen } from "./RuntimeReviewScreen";

const DIFF = ["--- a/app.py", "+++ b/app.py", "@@ -1 +1 @@", "-x = 1", "+x = 2", ""].join("\n");
const snapshot = (): ReviewSnapshot => ({
  project_root: "/repo",
  git_available: true,
  reason: null,
  git: { branch: "main", staged: [], unstaged: ["app.py"], untracked: ["nuevo.py"], truncated: false, commits: ["abc123 inicio"] },
  worktrees: [
    { path: "/repo", head: "", branch: "main", detached: false, bare: false, current: true, job_id: null, mission: null, job_status: null, cleanup: null, changes: 2, removable: false },
    { path: "/repo.worktrees/feature-x", head: "", branch: "feature-x", detached: false, bare: false, current: false, job_id: "job_1", mission: "Refactor del módulo app", job_status: "completed",
      cleanup: { status: "pending_confirmation", reason: "job_terminal", command: "git worktree remove /repo.worktrees/feature-x" }, changes: 0, removable: true },
  ],
  worktrees_truncated: false,
  conflicts: [{ id: "c1", state: "pending", conflict_type: "write_write", blocked_job_id: "job_2", conflicting_job_ids: ["job_1"], targets: ["app.py"], requested_mode: "write", existing_mode: "write", strategy: "", created_at: "2026-10-22T10:00:00Z" }],
  restore_points: [{ patch_id: "patch_1", turn_id: "turn-1", created_at: "2026-10-22T10:05:00Z", risk_class: "FILE_WRITE", changed_paths: ["app.py"], rollback_available: true, rollback_status: "none", diff: DIFF }],
});

describe("ReviewScreen", () => {
  beforeEach(() => setLanguage("es"));
  afterEach(cleanup);

  it("sin snapshot explica por qué no hay datos y no ofrece acciones", () => {
    render(<ReviewScreen unavailable="unsupported" />);
    expect(screen.getByRole("heading", { level: 1, name: "Revisión" })).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("No disponible en este motor");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("la tabla de worktrees es una region desplazable con nombre y foco de teclado", () => {
    render(<ReviewScreen review={snapshot()} />);
    const region = screen.getByRole("region", { name: "Tabla de worktrees, desplazable" });
    expect(region.getAttribute("tabindex")).toBe("0");
    expect(region.querySelector("table")).not.toBeNull();
  });

  it("pinta git, worktrees con su misión y limpieza, conflictos y puntos con vista previa", () => {
    render(<ReviewScreen review={snapshot()} onRefresh={() => {}} />);
    expect(screen.getByText("1 cambio sin preparar")).toBeTruthy();
    expect(screen.getByText("1 archivo sin seguimiento")).toBeTruthy();
    const rows = screen.getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText("actual")).toBeTruthy();
    expect(within(rows[1]).getByText("2 cambios")).toBeTruthy();
    expect(within(rows[2]).getByText("Refactor del módulo app")).toBeTruthy();
    expect(within(rows[2]).getByText("Completada")).toBeTruthy();
    expect(within(rows[2]).getByText("Limpio")).toBeTruthy();
    expect(within(rows[2]).getByText("Limpieza preparada: requiere confirmación estricta")).toBeTruthy();
    expect(within(rows[2]).getByText("git worktree remove /repo.worktrees/feature-x")).toBeTruthy();
    expect(within(rows[1]).queryByRole("button")).toBeNull();
    expect(within(rows[2]).queryByRole("button")).toBeNull(); // sin onRemoveWorktree no hay acción
    const conflict = screen.getByRole("article", { name: "app.py" });
    expect(conflict.textContent).toContain("Bloqueada: job_2 · Dueña: job_1");
    const toggle = screen.getByRole("button", { name: "Ver cambios" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById(toggle.getAttribute("aria-controls") ?? "")?.textContent).toContain("x = 2");
  });

  it("sin git sigue mostrando conflictos y puntos con el motivo", () => {
    render(<ReviewScreen review={{ ...snapshot(), git_available: false, git: null, worktrees: [], reason: "ValueError: not a git repository" }} />);
    expect(screen.getAllByText("Este proyecto no es un repositorio git o git no está disponible.").length).toBeGreaterThan(0);
    expect(screen.getByText("ValueError: not a git repository")).toBeTruthy();
    expect(screen.getByRole("article", { name: "app.py" })).toBeTruthy();
  });

  it("una carpeta no abierta como proyecto se explica sin mostrar el código", () => {
    render(<ReviewScreen review={{ ...snapshot(), git_available: false, git: null, worktrees: [], reason: "project_not_open" }} />);
    expect(screen.getAllByText(/aún no está abierta como proyecto/u).length).toBe(2);
    expect(screen.queryByText("project_not_open")).toBeNull();
  });

  it("el validador del contrato rechaza snapshots incoherentes o desbordados", () => {
    expect(isReviewSnapshot(snapshot())).toBe(true);
    expect(isReviewSnapshot({ ...snapshot(), git_available: false })).toBe(false);
    expect(isReviewSnapshot({ ...snapshot(), restore_points: [{ ...snapshot().restore_points[0], patch_id: "" }] })).toBe(false);
    expect(isReviewSnapshot({ ...snapshot(), worktrees: Array.from({ length: 51 }, () => snapshot().worktrees[0]) })).toBe(false);
    expect(isReviewSnapshot({ ...snapshot(), worktrees: [{ ...snapshot().worktrees[0], changes: -1 }] })).toBe(false);
  });
});

describe("RuntimeReviewScreen", () => {
  const listeners = new Set<(event: BridgeEvent) => void>();
  const requestReview = vi.fn((_conversation: string, _kind: string, _args: Record<string, unknown>, id: string) => id);
  const runTool = vi.fn((..._args: unknown[]) => "tool");
  const summary = (id: string): ConversationSummary => ({ conversation_id: id, title: id, project_id: "p".repeat(24), primary_working_directory: `/repo-${id}`, permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle", queued_position: null, created_at: "2026-01-01", updated_at: "2026-01-01", archived_at: null });
  const emit = (event: BridgeEvent) => act(() => { for (const receive of listeners) receive(event); });
  const reply = (index: number, review: unknown, id?: string) => {
    const [conversation, , , requestId] = requestReview.mock.calls[index];
    emit({ type: "review.snapshot", id: id ?? requestId, conversation_id: conversation, review } as BridgeEvent);
  };

  beforeEach(() => {
    setLanguage("es"); listeners.clear(); requestReview.mockClear(); runTool.mockClear();
    useNexoStore.setState({ sidecarState: "ready", activeConversationId: null, conversationsById: {}, conversationOrder: [], conversationTombstones: {}, turnInFlight: false, sendPending: false, messages: [], capabilities: { features: { review: 1 } } as never });
    useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: "a", conversations: [summary("a"), summary("b")] });
    (window as unknown as { nexo: Partial<NexoBridgeApi> }).nexo = {
      requestReview: requestReview as never, runTool: runTool as never, cancel: vi.fn(),
      onEvent: (callback) => { listeners.add(callback); return () => { listeners.delete(callback); }; }, onSidecarState: () => () => {},
    };
  });
  afterEach(() => { cleanup(); delete (window as unknown as { nexo?: unknown }).nexo; });

  it("pide review.get de la conversación activa e ignora respuestas ajenas", async () => {
    render(<RuntimeReviewScreen />);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(1));
    expect(requestReview.mock.calls[0].slice(0, 3)).toEqual(["a", "review.get", {}]);
    reply(0, snapshot(), "otra-peticion");
    expect(screen.queryByRole("table")).toBeNull();
    reply(0, snapshot());
    expect(await screen.findByRole("table")).toBeTruthy();
  });

  it("una respuesta que no cumple el contrato se muestra como error, no como datos", async () => {
    render(<RuntimeReviewScreen />);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(1));
    reply(0, { ...snapshot(), worktrees: "nope" });
    expect((await screen.findByRole("alert")).textContent).toContain("no cumple el contrato");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("sin la feature review no pide nada y lo explica", () => {
    useNexoStore.setState({ capabilities: { features: {} } as never });
    render(<RuntimeReviewScreen />);
    expect(requestReview).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toContain("No disponible en este motor");
  });

  it("restaura con restore_patch del punto y recarga tras el resultado ok", async () => {
    render(<RuntimeReviewScreen />);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(1));
    reply(0, snapshot());
    fireEvent.click(await screen.findByRole("button", { name: "Ver cambios" }));
    const revert = await screen.findByRole("button", { name: "Revertir el turno" });
    fireEvent.click(revert);
    expect(runTool).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revertir el turno" }));
    expect(runTool).toHaveBeenCalledTimes(1);
    expect(runTool.mock.calls[0].slice(0, 3)).toEqual(["a", "restore_patch", { patch_id: "patch_1" }]);
    emit({ type: "tool.result", conversation_id: "a", id: runTool.mock.calls[0][6] as string, name: "restore_patch", result: { status: "ok" } } as BridgeEvent);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(2), { timeout: 2000 });
  });

  it("borra un worktree gestionado solo con el plan del runtime y el token escrito", async () => {
    render(<RuntimeReviewScreen />);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(1));
    reply(0, snapshot());
    fireEvent.click(await screen.findByRole("button", { name: "Borrar el worktree /repo.worktrees/feature-x" }));
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(2));
    const [, kind, args, planId] = requestReview.mock.calls[1];
    expect([kind, args]).toEqual(["review.worktree.remove", { target: "/repo.worktrees/feature-x" }]);
    const plan = { target: "/repo.worktrees/feature-x", name: "feature-x", path: "/repo.worktrees/feature-x", command: "git worktree remove /repo.worktrees/feature-x", status: "approval_required",
      approval_id: "hgrant_1", confirmation_token: "remove feature-x", expires_at: "2026-10-22T10:10:00Z", returncode: null, stderr: null };
    emit({ type: "review.worktree.result", id: planId, conversation_id: "a", result: plan } as BridgeEvent);
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "Borrar worktree" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "remove feature-x" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(3));
    const [, , confirmed, runId] = requestReview.mock.calls[2];
    expect(confirmed).toEqual({ target: "/repo.worktrees/feature-x", approval_id: "hgrant_1", confirmation_token: "remove feature-x" });
    emit({ type: "review.worktree.result", id: runId, conversation_id: "a", result: { ...plan, status: "removed", approval_id: null, confirmation_token: null, expires_at: null, returncode: 0, stderr: "" } } as BridgeEvent);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(4));
    expect(requestReview.mock.calls[3][1]).toBe("review.get");
    expect(screen.getByText("Worktree feature-x borrado.")).toBeTruthy();
  });

  it("cancelar el diálogo de borrado no ejecuta nada", async () => {
    render(<RuntimeReviewScreen />);
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(1));
    reply(0, snapshot());
    fireEvent.click(await screen.findByRole("button", { name: "Borrar el worktree /repo.worktrees/feature-x" }));
    await waitFor(() => expect(requestReview).toHaveBeenCalledTimes(2));
    emit({ type: "review.worktree.result", id: requestReview.mock.calls[1][3], conversation_id: "a", result: { target: "/repo.worktrees/feature-x", name: "feature-x", path: "/repo.worktrees/feature-x",
      command: "git worktree remove x", status: "approval_required", approval_id: "hgrant_1", confirmation_token: "remove feature-x", expires_at: "2026-10-22T10:10:00Z", returncode: null, stderr: null } } as BridgeEvent);
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancelar" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(requestReview).toHaveBeenCalledTimes(2);
  });
});
