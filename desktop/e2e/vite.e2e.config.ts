// Config de Vite para los E2E: la del renderer + acceso a la ruta real de node_modules
// (en worktrees locales es una junction fuera de la raiz y Vite bloqueaba las fuentes Geist,
// con lo que capturas y contraste se median con otra fuente) y sin HMR (la CSP de dev solo
// abre ws://localhost:5173).
import { realpathSync } from "node:fs";
import { resolve } from "node:path";
import { mergeConfig } from "vite";
import base from "../vite.config";

const root = resolve(__dirname, "..");

export default mergeConfig(base, {
  server: { hmr: false, fs: { allow: [root, realpathSync(resolve(root, "node_modules"))] } },
});
