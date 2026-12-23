import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const styles = readFileSync(resolve(process.cwd(), "src/renderer/shell/shell.css"), "utf8").replace(/\r\n/g, "\n");

describe("layout responsive del armazón v1", () => {
  it("permite desplazar la barra lateral y encoger el contenido principal", () => {
    expect(styles).toMatch(/\.side\s*\{[^}]*overflow:\s*auto;/u);
    expect(styles).toMatch(/\.shell-body\s*\{[^}]*min-height:\s*0;/u);
    expect(styles).toMatch(/\.shell-main\s*\{[^}]*min-width:\s*0;[^}]*overflow:\s*auto;/u);
  });

  it("superpone la barra lateral y respeta el espacio del riel en ventanas estrechas", () => {
    expect(styles).toMatch(/@media \(max-width: 900px\)\s*\{\s*\.side\s*\{[^}]*position:\s*fixed;[^}]*left:\s*56px;[^}]*width:\s*min\(300px,\s*calc\(100vw - 56px\)\);/u);
    expect(styles).toMatch(/@media \(max-width: 600px\)\s*\{[^}]*\}[\s\S]*?\.side\s*\{\s*left:\s*48px;/u);
  });
});
