// Render markdown-ish del mensaje AUTORITATIVO a nodos React (tipografia v1 de
// la respuesta de Nexo, sin burbuja; estilos en chat.css bajo .chat-v1). Nunca usa
// dangerouslySetInnerHTML: todo se construye como elementos, asi la salida del
// modelo no puede inyectar HTML. Soporta: bloques de codigo/diff (via
// splitBlocks), encabezados, listas, citas, y en linea `code`, **negrita**,
// *cursiva*, enlaces y URLs.
import { Fragment, memo, useMemo, type ReactNode } from "react";
import { DiffView } from "../diff/DiffView";
import { parseUnifiedDiff } from "../diff/unifiedDiff";
import { i18n } from "../i18n";
import { useNexoStore } from "../store";
import { splitBlocks, type MdBlock } from "../markdown";
import { CodeBlock } from "./CodeBlock";

interface Props {
  text: string;
}

export const Markdown = memo(function Markdown({ text }: Props) {
  const blocks = useMemo(() => splitBlocks(text), [text]);
  return (
    <div className="cv-md">
      {blocks.map((b, i) => (
        <BlockView key={i} block={b} idx={i} />
      ))}
    </div>
  );
});

function BlockView({ block, idx }: { block: MdBlock; idx: number }) {
  if (block.type === "code") {
    return <CodeBlock lang={block.lang} content={block.content} />;
  }
  if (block.type === "diff") {
    return <DiffBlock content={block.content} />;
  }
  return <TextBlock content={block.content} keyBase={`t${idx}`} />;
}

// Bloque `diff` del mensaje: si trae cabeceras/hunks se abre con el DiffView compacto
// (un visor por archivo); si es solo un fragmento de lineas +/- se colorea como codigo.
function DiffBlock({ content }: { content: string }) {
  const parsed = useMemo(() => parseUnifiedDiff(content), [content]);
  if (parsed.files.length === 0) return <CodeBlock lang="diff" content={content} />;
  return (
    <div className="cv-diff-list">
      {parsed.files.map((file, index) => (
        <div className="cv-diff" key={`${file.path}:${index}`}>
          <DiffView file={file} maxHeight={320} />
        </div>
      ))}
    </div>
  );
}

// Render de un bloque de texto: agrupa listas, detecta encabezados y citas, y
// separa parrafos por lineas en blanco.
function TextBlock({ content, keyBase }: { content: string; keyBase: string }) {
  const lines = content.split("\n");
  const out: ReactNode[] = [];
  let paragraph: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let quote: string[] = [];

  const flushParagraph = (k: string) => {
    if (paragraph.length === 0) return;
    out.push(
      <p key={k} className="cv-md-p">
        {paragraph.map((ln, i) => (
          <Fragment key={i}>
            {i > 0 ? <br /> : null}
            {inline(ln, `${k}-${i}`)}
          </Fragment>
        ))}
      </p>,
    );
    paragraph = [];
  };

  const flushList = (k: string) => {
    if (!list) return;
    const items = list.items;
    out.push(
      list.ordered ? (
        <ol key={k} className="cv-md-list">
          {items.map((it, i) => (
            <li key={i}>{inline(it, `${k}-${i}`)}</li>
          ))}
        </ol>
      ) : (
        <ul key={k} className="cv-md-list">
          {items.map((it, i) => (
            <li key={i}>{inline(it, `${k}-${i}`)}</li>
          ))}
        </ul>
      ),
    );
    list = null;
  };

  const flushQuote = (k: string) => {
    if (quote.length === 0) return;
    out.push(
      <blockquote key={k} className="cv-md-quote">
        {quote.map((ln, i) => (
          <Fragment key={i}>
            {i > 0 ? <br /> : null}
            {inline(ln, `${k}-${i}`)}
          </Fragment>
        ))}
      </blockquote>,
    );
    quote = [];
  };

  lines.forEach((raw, idx) => {
    const k = `${keyBase}-${idx}`;
    const line = raw;

    if (line.trim() === "") {
      flushParagraph(`${k}-p`);
      flushList(`${k}-l`);
      flushQuote(`${k}-q`);
      return;
    }

    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      flushParagraph(`${k}-p`);
      flushList(`${k}-l`);
      flushQuote(`${k}-q`);
      const level = heading[1].length;
      const Tag = `h${Math.min(level + 1, 6)}` as "h2";
      out.push(
        <Tag key={`${k}-h`} className="cv-md-h">
          {inline(heading[2], `${k}-h`)}
        </Tag>,
      );
      return;
    }

    const ol = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    if (ol || ul) {
      flushParagraph(`${k}-p`);
      flushQuote(`${k}-q`);
      const ordered = Boolean(ol);
      const item = ol ? ol[2] : ul ? ul[1] : "";
      // Se usa una local (current) para que el estrechamiento a no-null aguante
      // dentro del closure del forEach.
      let current = list;
      if (!current || current.ordered !== ordered) {
        flushList(`${k}-l`);
        current = { ordered, items: [] };
        list = current;
      }
      current.items.push(item);
      return;
    }

    const q = line.match(/^\s*>\s?(.*)$/);
    if (q) {
      flushParagraph(`${k}-p`);
      flushList(`${k}-l`);
      quote.push(q[1]);
      return;
    }

    // Linea normal: parte de un parrafo.
    flushList(`${k}-l`);
    flushQuote(`${k}-q`);
    paragraph.push(line);
  });

  flushParagraph(`${keyBase}-pend-p`);
  flushList(`${keyBase}-pend-l`);
  flushQuote(`${keyBase}-pend-q`);

  return <>{out}</>;
}

// --- Formato en linea ---

// Primero se aisla el codigo en linea (`...`) para no formatear dentro de el;
// el resto pasa por el parser de enfasis/enlaces.
function inline(text: string, key: string): ReactNode[] {
  const parts = text.split(/(`[^`]+`)/g);
  const nodes: ReactNode[] = [];
  parts.forEach((part, i) => {
    if (/^`[^`]+`$/.test(part)) {
      nodes.push(
        <code className="cv-md-code" key={`${key}-c${i}`}>
          {part.slice(1, -1)}
        </code>,
      );
    } else if (part.length > 0) {
      nodes.push(...emphasis(part, `${key}-e${i}`));
    }
  });
  return nodes;
}

// Descenso recursivo por prioridad: negrita > cursiva > enlace > URL. Cada paso
// consume el tramo emparejado y recurre sobre el resto (termina siempre).
const RULES: {
  re: RegExp;
  make: (m: RegExpMatchArray, k: string) => ReactNode;
}[] = [
  {
    re: /\*\*([^*]+)\*\*/,
    make: (m, k) => <strong key={k}>{emphasis(m[1], `${k}b`)}</strong>,
  },
  {
    // Solo asterisco para cursiva: evita falsos positivos con snake_case.
    re: /\*([^*\n]+)\*/,
    make: (m, k) => <em key={k}>{emphasis(m[1], `${k}i`)}</em>,
  },
  {
    re: /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/,
    make: (m, k) => (
      <a key={k} href={m[2]} target="_blank" rel="noreferrer noopener">
        {m[1]}
      </a>
    ),
  },
  {
    re: /(https?:\/\/[^\s<]+)/,
    make: (m, k) => (
      <a key={k} href={m[1]} target="_blank" rel="noreferrer noopener">
        {m[1]}
      </a>
    ),
  },
  {
    re: /((?:[A-Za-z]:\\|\/)[^\s`"'<>]+)/,
    make: (m, k) => (
      <button
        type="button"
        className="cv-md-path"
        key={k}
        title={i18n.t("chat:md.openPath", { path: m[1] })}
        onClick={() => useNexoStore.getState().openFile(m[1])}
      >
        {m[1]}
      </button>
    ),
  },
];

function emphasis(text: string, key: string): ReactNode[] {
  let best: { idx: number; len: number; node: ReactNode } | null = null;
  for (let p = 0; p < RULES.length; p++) {
    const m = text.match(RULES[p].re);
    if (m && m.index !== undefined) {
      if (best === null || m.index < best.idx) {
        best = {
          idx: m.index,
          len: m[0].length,
          node: RULES[p].make(m, `${key}-${p}-${m.index}`),
        };
      }
    }
  }
  if (!best) return [text];
  const before = text.slice(0, best.idx);
  const after = text.slice(best.idx + best.len);
  return [
    ...(before ? emphasis(before, `${key}a`) : []),
    best.node,
    ...(after ? emphasis(after, `${key}z`) : []),
  ];
}
