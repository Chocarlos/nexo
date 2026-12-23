import { describe, expect, it } from "vitest";

import { resolveDevRendererUrl } from "./devRendererUrl";

describe("resolveDevRendererUrl", () => {
  it("usa el servidor Vite local por defecto", () => {
    expect(resolveDevRendererUrl(undefined)).toBe("http://localhost:5173");
  });

  it.each([
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://127.12.34.56:5173",
    "http://[::1]:5173",
  ])("acepta un origen de desarrollo de loopback: %s", (url) => {
    expect(resolveDevRendererUrl(url)).toBe(url);
  });

  it.each([
    "https://example.com",
    "https://localhost:5173",
    "http://example.com:5173",
    "http://localhost.example.com:5173",
    "http://127.0.0.1.example.com:5173",
    "http://0.0.0.0:5173",
    "file:///tmp/index.html",
    "data:text/html,<script>alert(1)</script>",
    "http://user:secret@localhost:5173",
    "localhost:5173",
    "",
    " http://localhost:5173",
  ])("rechaza un override que expondria o volveria ambiguo el preload: %s", (url) => {
    expect(() => resolveDevRendererUrl(url)).toThrow(/NEXO_RENDERER_URL/u);
  });
});
