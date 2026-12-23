// Bloque de codigo cercado con cabecera (lenguaje + copiar). Mono, scroll
// horizontal. El contenido se renderiza como texto plano (nunca HTML) para
// evitar inyeccion desde la salida del modelo. Un bloque `diff` sin cabeceras
// de archivo (que el parser de diffs no puede abrir) se colorea por linea.
import { memo, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Ic } from "../shell/Ic";
import { useComposerBus } from "./composerBus";

interface Props {
  lang: string;
  content: string;
}

/** Por encima de este numero de lineas el bloque ofrece contraerse. */
export const COLLAPSIBLE_LINES = 24;

function lineClass(line: string): string {
  if (line.startsWith("+") && !line.startsWith("+++")) return "cv-ln add";
  if (line.startsWith("-") && !line.startsWith("---")) return "cv-ln del";
  if (line.startsWith("@@")) return "cv-ln hunk";
  return "cv-ln";
}

export const CodeBlock = memo(function CodeBlock({ lang, content }: Props) {
  const { t } = useTranslation("chat");
  const [copied, setCopied] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [inserted, setInserted] = useState(false);
  const lineCount = content.split("\n").length;
  const collapsible = lineCount > COLLAPSIBLE_LINES;
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), 1200);
    } catch {
      // el portapapeles puede estar bloqueado; se ignora en silencio
    }
  };

  // Solo escribe en el compositor (nunca envia): el usuario revisa y decide.
  const insert = () => {
    useComposerBus.getState().insert(`\`\`\`${lang}\n${content.replace(/\n$/, "")}\n\`\`\``);
    setInserted(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setInserted(false), 1200);
  };

  const isDiff = lang === "diff" || lang === "patch";
  return (
    <div className="cv-code">
      <div className="cv-code-bar">
        <span className="cv-code-lang mono">{lang || t("code.text")}</span>
        {collapsible ? (
          <button type="button" className="btn sm ghost" onClick={() => setCollapsed((value) => !value)} aria-expanded={!collapsed} aria-label={t(collapsed ? "code.expandLabel" : "code.collapseLabel", { lines: lineCount })}>
            <Ic name={collapsed ? "chevD" : "up"} size="s" />
            <span>{t(collapsed ? "code.expand" : "code.collapse")}</span>
          </button>
        ) : null}
        <button type="button" className="btn sm ghost" onClick={insert} aria-label={t("code.insertLabel")}>
          <Ic name={inserted ? "check" : "plus"} size="s" />
          <span aria-live="polite">{inserted ? t("code.inserted") : t("code.insert")}</span>
        </button>
        <button type="button" className="btn sm ghost" onClick={copy} aria-label={t("code.copyLabel")}>
          <Ic name={copied ? "check" : "copy"} size="s" />
          <span aria-live="polite">{copied ? t("code.copied") : t("code.copy")}</span>
        </button>
      </div>
      <pre className={`cv-pre${collapsed ? " is-collapsed" : ""}`} tabIndex={0} role="group" aria-label={lang || t("code.text")}>
        <code>
          {isDiff
            ? content.split("\n").map((line, index) => (
                <span key={index} className={lineClass(line)}>{line}{"\n"}</span>
              ))
            : content}
        </code>
      </pre>
    </div>
  );
});
