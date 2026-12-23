// Segmentador markdown-ish PURO (sin JSX) para el mensaje autoritativo.
// Separa texto en bloques: codigo cercado, diff, o texto plano. La deteccion de
// diff es conservadora (exige cabecera git o hunk @@) para no confundir listas
// YAML u otros bloques con guiones. El render a nodos React vive en
// components/Markdown.tsx; aqui solo se decide la estructura para poder probarla.

export type MdBlock =
  | { type: "code"; lang: string; content: string }
  | { type: "diff"; content: string }
  | { type: "text"; content: string };

const FENCE = /^(\s*)(`{3,}|~{3,})(.*)$/;

export function splitBlocks(source: string): MdBlock[] {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const blocks: MdBlock[] = [];
  let textBuf: string[] = [];

  const flushText = () => {
    if (textBuf.length === 0) return;
    const content = textBuf.join("\n");
    if (content.trim().length > 0) blocks.push({ type: "text", content });
    textBuf = [];
  };

  let i = 0;
  while (i < lines.length) {
    const open = lines[i].match(FENCE);
    if (open) {
      const marker = open[2][0]; // ` o ~
      const lang = open[3].trim().toLowerCase();
      const body: string[] = [];
      i++;
      while (i < lines.length) {
        const close = lines[i].match(FENCE);
        if (close && close[2][0] === marker && close[3].trim() === "") {
          i++; // consume el cierre
          break;
        }
        body.push(lines[i]);
        i++;
      }
      flushText();
      const content = body.join("\n");
      const isDiff =
        lang === "diff" || lang === "patch" || looksLikeDiff(content);
      blocks.push(
        isDiff
          ? { type: "diff", content }
          : { type: "code", lang: lang || "text", content },
      );
      continue;
    }
    textBuf.push(lines[i]);
    i++;
  }
  flushText();
  return blocks;
}

// Heuristica conservadora: solo es diff si hay cabecera `diff --git` o un hunk
// `@@ -.. +.. @@` acompanado de al menos una linea +/-. Evita falsos positivos
// con listas ("- item") o texto con signos.
export function looksLikeDiff(text: string): boolean {
  const lines = text.split("\n").slice(0, 80);
  let hunk = false;
  let git = false;
  let addDel = 0;
  for (const ln of lines) {
    if (/^diff --git /.test(ln)) git = true;
    else if (/^@@+ -\d/.test(ln)) hunk = true;
    else if (/^\+\+\+ /.test(ln) || /^--- /.test(ln)) addDel += 1;
    else if (/^[+-](?![+-])/.test(ln)) addDel += 1;
  }
  return git || (hunk && addDel >= 1);
}
