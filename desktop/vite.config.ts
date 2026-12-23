import react from "@vitejs/plugin-react";
// `vitest/config` reexporta el defineConfig de Vite con el campo `test` tipado.
import { defineConfig } from "vitest/config";

// El renderer lo sirve Vite (dev) y lo empaqueta a `dist/` (prod). El proceso
// main y el preload se construyen aparte con esbuild (ver package.json).
export default defineConfig({
  root: __dirname,
  // Rutas relativas: el index.html empaquetado se carga por file:// en prod.
  base: "./",
  plugins: [
    react(),
    {
      // Solo en DEV: relaja la CSP del index.html para el preamble inline de
      // @vitejs/plugin-react y abre connect-src al dev server + HMR. El build de
      // produccion conserva la CSP estricta del index.html (ctx.server ausente).
      name: "nexo-csp-dev",
      transformIndexHtml(html, ctx) {
        if (!ctx.server) return html;
        return html
          .replace("script-src 'self'", "script-src 'self' 'unsafe-inline'")
          .replace("connect-src 'self'", "connect-src 'self' ws://localhost:5173 http://localhost:5173");
      },
    },
  ],
  server: {
    port: 5173,
    strictPort: true,
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    // Electron 31 => Chromium 126; podemos apuntar a un target moderno.
    target: "chrome126",
    sourcemap: true,
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
    // Idioma fijo (es-ES) y polyfills de jsdom que necesitan react-aria (CSS.escape).
    setupFiles: ["src/renderer/testSetup.ts"],
  },
});
