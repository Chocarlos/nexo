// Un item de menu bloqueado atenua icono y etiqueta, pero su explicacion («por que no puedes pulsarlo»)
// tiene que seguir legible: con el opacity .45 de nexo.css sobre todo el item, «Activa otra conversacion
// antes de borrar esta» era casi invisible y el boton parecia roto. El CSS no corre en jsdom, asi que se
// protege la regla en el propio archivo.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(process.cwd(), "src/renderer/ui/ui.css"), "utf8").replace(/\r\n/g, "\n");
const rule = (selector: string): string => {
  const start = css.indexOf(`${selector} {`);
  expect(start, `regla ${selector}`).toBeGreaterThanOrEqual(0);
  return css.slice(start, css.indexOf("}", start) + 1);
};

describe("items de menu bloqueados", () => {
  it("no atenuan el item entero: solo icono, etiqueta y atajo", () => {
    expect(rule(".mi[data-disabled]")).toMatch(/opacity:\s*1\b/);
    expect(css).toMatch(/\.mi\[data-disabled\] > \.ic:first-child,\s*\.mi\[data-disabled\] \.mi-l,\s*\.mi\[data-disabled\] \.mi-end\s*\{\s*opacity:\s*0\.45/);
  });

  it("la explicacion usa el color secundario del texto, con contraste suficiente", () => {
    expect(rule(".mi[data-disabled] .mi-d")).toMatch(/color:\s*var\(--tx2\)/);
  });
});
