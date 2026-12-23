// Pestaña «Terminal» del panel derecho: registro de los comandos y tests que el runtime
// ejecutó en esta conversación (tool.result de herramientas de shell), con su estado,
// duración y salida tal como la entrega el bridge (ya redactada). No es una consola
// interactiva: aquí no se escribe ni se lanza nada.
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { toolResultTone } from "../components/ToolResultRow";
import { useNexoStore, type ToolResultEntry } from "../store";
import { Icon } from "../ui";
import "./terminal.css";

export const COMMAND_TOOLS: readonly string[] = [
  "run_command", "run_safe_command", "run_read_only_command", "run_tests", "run_relevant_tests", "run_full_test_suite",
];
const MAX_SHOWN = 4000;
const NO_RESULTS: readonly ToolResultEntry[] = [];

function commandLine(entry: ToolResultEntry): string {
  const args = entry.result.args && typeof entry.result.args === "object" && !Array.isArray(entry.result.args) ? entry.result.args as Record<string, unknown> : {};
  for (const key of ["command", "cmd"]) {
    const value = args[key];
    if (typeof value === "string" && value.trim()) return value.trim();
    if (Array.isArray(value) && value.every((part) => typeof part === "string")) return value.join(" ");
  }
  const paths = Array.isArray(args.paths) ? args.paths.filter((path): path is string => typeof path === "string") : [];
  return paths.length > 0 ? `${entry.name} ${paths.join(" ")}` : entry.name;
}

function clip(text: string): string {
  return text.length > MAX_SHOWN ? `${text.slice(0, MAX_SHOWN)}…` : text;
}

export function CommandLog() {
  const { t } = useTranslation(["shell", "diff"]);
  const results = useNexoStore((s) => (s.activeConversationId ? s.conversationsById[s.activeConversationId]?.toolResults ?? NO_RESULTS : NO_RESULTS));
  const commands = results.filter((entry) => COMMAND_TOOLS.includes(entry.name));
  const lastRef = useRef<HTMLLIElement>(null);
  const last = commands[commands.length - 1]?.id;
  // El comando nuevo queda a la vista, como en una terminal.
  useEffect(() => { lastRef.current?.scrollIntoView?.({ block: "end" }); }, [last]);

  if (commands.length === 0) {
    return (
      <div className="tl-empty">
        <span className="tl-empty-ic"><Icon name="terminal" /></span>
        <p className="tl-empty-t">{t("terminal.emptyTitle")}</p>
        <p className="meta">{t("terminal.emptyHint")}</p>
      </div>
    );
  }
  return (
    <ol className="tl" aria-label={t("terminal.label")}>
      {commands.map((entry) => {
        const status = typeof entry.result.status === "string" ? entry.result.status : "";
        const tone = toolResultTone(status);
        const output = [entry.result.output, entry.result.error, entry.result.blocked_reason].filter((part): part is string => typeof part === "string" && part.length > 0).join("\n");
        const duration = typeof entry.result.duration_ms === "number" && entry.result.duration_ms >= 0 ? Math.round(entry.result.duration_ms) : null;
        const statusLabel = status === "ok" ? t("diff:tool.ok") : tone === "bad" ? t("diff:tool.error") : status === "blocked" ? t("diff:tool.blockedStatus") : status === "cancelled" ? t("diff:tool.cancelled") : status || t("diff:tool.noStatus");
        return (
          <li key={entry.id} ref={entry.id === last ? lastRef : undefined} className={`tl-item tl-${tone}`}>
            <div className="tl-head">
              <span className="tl-prompt mono" aria-hidden="true">$</span>
              <code className="tl-cmd mono">{commandLine(entry)}</code>
              <span className={`pill ${tone === "ok" ? "ok" : tone === "bad" ? "bad" : "mut"}`}>{statusLabel}</span>
              {duration !== null ? <span className="meta">{t("terminal.duration", { ms: duration })}</span> : null}
            </div>
            <pre className="tl-out mono">{output ? clip(output) : <span className="meta">{t("terminal.noOutput")}</span>}</pre>
          </li>
        );
      })}
    </ol>
  );
}
