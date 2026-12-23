// Fila plegable de un `tool.result` recibido del bridge. Muestra SOLO lo que llego:
// nombre de la herramienta, estado (`result.status`) y el resultado ya redactado por el
// bridge, argumentos saneados y duracion medida cuando el runtime los entrega.
import { BlockedHelp } from "./BlockedHelp";
import { memo, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Ic } from "../shell/Ic";
import type { ToolResultEntry } from "../store";
import "./toolResult.css";

/** Tope de caracteres pintados por bloque (el bridge ya redacta a 2000 por campo). */
const MAX_SHOWN = 4000;

export type ToolResultTone = "ok" | "bad" | "neutral";

export function toolResultTone(status: unknown): ToolResultTone {
  if (status === "ok") return "ok";
  if (status === "error" || status === "failed") return "bad";
  return "neutral";
}

function clip(text: string): string {
  return text.length > MAX_SHOWN ? `${text.slice(0, MAX_SHOWN)}…` : text;
}

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2) ?? "";
  } catch {
    return "";
  }
}

function nonEmptyObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) && Object.keys(value).length > 0;
}

export const ToolResultRow = memo(function ToolResultRow({ entry }: { readonly entry: ToolResultEntry }) {
  const { t } = useTranslation("diff");
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  const status = typeof entry.result.status === "string" ? entry.result.status : "";
  const tone = toolResultTone(status);
  const output = typeof entry.result.output === "string" && entry.result.output.length > 0 ? entry.result.output : "";
  const errorText = typeof entry.result.error === "string" ? entry.result.error : "";
  const blocked = typeof entry.result.blocked_reason === "string" ? entry.result.blocked_reason : "";
  const artifacts = nonEmptyObject(entry.result.artifacts) ? entry.result.artifacts : null;
  const args = nonEmptyObject(entry.result.args) ? entry.result.args : null;
  const duration = typeof entry.result.duration_ms === "number" && Number.isInteger(entry.result.duration_ms)
    && entry.result.duration_ms >= 0 && entry.result.duration_ms <= 1e9 ? entry.result.duration_ms : null;
  const hasBody = output !== "" || errorText !== "" || blocked !== "" || artifacts !== null || args !== null || duration !== null;
  const statusLabel = status === "ok" ? t("tool.ok")
    : tone === "bad" ? t("tool.error")
    : status === "blocked" ? t("tool.blockedStatus")
    : status === "cancelled" ? t("tool.cancelled")
    : status !== "" ? status : t("tool.noStatus");
  return (
    <div className={`tr tr-${tone}`} data-testid="tool-result">
      <button
        type="button"
        className="act tr-head"
        aria-expanded={open}
        aria-controls={open ? bodyId : undefined}
        aria-label={t("tool.toggle", { name: entry.name, status: statusLabel })}
        onClick={() => setOpen((v) => !v)}
      >
        <Ic name={open ? "chevD" : "chevR"} size="s" />
        <span className="tr-name mono">{entry.name}</span>
        <span className={`tr-status tr-status-${tone}`}>{statusLabel}</span>
      </button>
      {open ? (
        <div id={bodyId} className="tr-body rise" role="group" aria-label={t("tool.bodyLabel", { name: entry.name })}>
          {hasBody ? (
            <>
              {args ? <ResultBlock label={t("tool.args")} text={asText(args)} /> : null}
              {duration !== null ? <ResultBlock label={t("tool.duration")} text={`${duration} ms`} /> : null}
              {output ? <ResultBlock label={t("tool.output")} text={output} /> : null}
              {errorText ? <ResultBlock label={t("tool.errorLabel")} text={errorText} /> : null}
              {blocked ? <ResultBlock label={t("tool.blocked")} text={blocked} /> : null}
              {blocked ? <BlockedHelp reason={blocked} /> : null}
              {artifacts ? <ResultBlock label={t("tool.artifacts")} text={asText(artifacts)} /> : null}
            </>
          ) : (
            <p className="meta">{t("tool.noContent")}</p>
          )}
        </div>
      ) : null}
    </div>
  );
});

function ResultBlock({ label, text }: { label: string; text: string }) {
  return (
    <div className="tr-block">
      <span className="lbl">{label}</span>
      <pre className="tr-pre mono">{clip(text)}</pre>
    </div>
  );
}
