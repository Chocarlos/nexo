import { describe, expect, it } from "vitest";
import { cssEscape } from "./testSetup";

describe("polyfill de CSS.escape para jsdom", () => {
  it("esta registrado de forma global por el setup de vitest", () => {
    expect(typeof CSS.escape).toBe("function");
  });

  it("sigue el algoritmo de CSSOM", () => {
    expect(cssEscape("abc-_9")).toBe("abc-_9");
    expect(cssEscape("1a")).toBe("\\31 a");
    expect(cssEscape("-1a")).toBe("-\\31 a");
    expect(cssEscape("-")).toBe("\\-");
    expect(cssEscape('a"b\\c')).toBe('a\\"b\\\\c');
    expect(cssEscape("a b")).toBe("a\\ b");
    expect(cssEscape("\u0000x")).toBe("�x");
    expect(cssEscape("\u0001")).toBe("\\1 ");
    expect(cssEscape("éñ")).toBe("éñ");
  });

  it("produce selectores validos para claves arbitrarias", () => {
    const node = document.createElement("div");
    node.setAttribute("data-key", 'x"y z:1');
    document.body.append(node);
    expect(document.querySelector(`[data-key="${CSS.escape('x"y z:1')}"]`)).toBe(node);
    expect(() => document.querySelector(`#${CSS.escape("1-id")}`)).not.toThrow();
    node.remove();
  });
});
