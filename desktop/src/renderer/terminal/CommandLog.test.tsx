import "../i18n";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { ConversationSummary } from "../../shared/protocol";
import { useNexoStore, type ToolResultEntry } from "../store";
import { CommandLog } from "./CommandLog";

const ID = "c-term";
const summary: ConversationSummary = {
  conversation_id: ID, title: "Terminal", project_id: null, primary_working_directory: null,
  permission_mode: "ask", reasoning_effort: "medium", model_target_id: "auto", runtime_status: "idle",
  queued_position: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:01Z", archived_at: null,
};
const entry = (name: string, result: Record<string, unknown>, id = name): ToolResultEntry => ({ id, name, result, createdAt: 0 });
function setResults(toolResults: ToolResultEntry[]): void {
  useNexoStore.setState((state) => ({ conversationsById: { ...state.conversationsById, [ID]: { ...state.conversationsById[ID], toolResults } } }));
}

beforeEach(() => {
  Element.prototype.scrollIntoView = () => undefined;
  useNexoStore.setState({ activeConversationId: null, conversationOrder: [], conversationsById: {}, conversationTombstones: {} });
  useNexoStore.getState().applyEvent({ type: "conversation.catalog", active_conversation_id: ID, conversations: [summary] });
});
afterEach(cleanup);

describe("CommandLog", () => {
  it("sin comandos lo dice sin inventar actividad", () => {
    setResults([entry("read_file", { status: "ok", output: "x" })]);
    render(<CommandLog />);
    expect(screen.getByText("Sin comandos todavía")).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("lista solo herramientas de shell con su comando, estado, duracion y salida real", () => {
    setResults([
      entry("run_command", { status: "ok", args: { command: "git status --short" }, output: " M app.py", duration_ms: 120 }, "a"),
      entry("search_files", { status: "ok", output: "no es un comando" }, "b"),
      entry("run_tests", { status: "failed", args: { paths: ["tests/test_app.py"] }, error: "1 failed" }, "c"),
    ]);
    render(<CommandLog />);
    const items = within(screen.getByRole("list", { name: "Comandos ejecutados en esta conversación" })).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0].textContent).toContain("git status --short");
    expect(items[0].textContent).toContain("120 ms");
    expect(items[0].textContent).toContain("M app.py");
    expect(items[1].textContent).toContain("run_tests tests/test_app.py");
    expect(items[1].textContent).toContain("1 failed");
    expect(document.body.textContent).not.toContain("no es un comando");
  });
});
