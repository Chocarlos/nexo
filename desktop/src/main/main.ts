// Proceso main de Electron: ventana, arranque/supervision del sidecar, IPC y
// apagado limpio.
//
// Seguridad de la BrowserWindow: contextIsolation + sandbox + sin nodeIntegration.
// El renderer solo habla con el sidecar a traves de `window.nexo` (preload).
// Navegacion, ventanas nuevas, webviews y permisos web: securityGuards.ts.

import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

import { app, BrowserWindow, nativeTheme } from "electron";

import { PROTOCOL_VERSION } from "../shared/protocol";
import { resolveDevRendererUrl } from "./devRendererUrl";
import { forwardSidecarToRenderer, registerIpcMain, type IpcRegistration, type RendererBridge } from "./ipc";
import { appFileRendererOrigin, devServerRendererOrigin } from "./navigationPolicy";
import { installPermissionGuards, installWebContentsGuards } from "./securityGuards";
import { Sidecar, type SpawnConfig } from "./sidecar";
import { bridgeArgsForBinary, bridgeArgsForPython } from "./spawnConfig";
import { chromeBackground, chromeColors, usesTitleBarOverlay, windowChromeOptions, type ChromeTheme } from "./windowChrome";

// Valida antes de crear sidecar/ventana: un origen remoto no puede recibir el
// preload privilegiado. El paquete ignora esta variable exclusiva de Vite.
const DEV_SERVER_URL = app.isPackaged
  ? null
  : resolveDevRendererUrl(process.env.NEXO_RENDERER_URL);
// Renderer empaquetado por Vite (base "./"): dist/index.html junto al bundle.
const PACKAGED_RENDERER_ENTRY = path.join(__dirname, "..", "dist", "index.html");
// Antes de crear cualquier webContents: solo el documento de la app puede
// cargarse en una ventana (y recibir el preload privilegiado).
const RENDERER_ORIGIN = DEV_SERVER_URL === null
  ? appFileRendererOrigin(pathToFileURL(PACKAGED_RENDERER_ENTRY).href, process.platform)
  : devServerRendererOrigin(DEV_SERVER_URL);
installWebContentsGuards(RENDERER_ORIGIN);
const DEV_LOAD_RETRIES = 40;
const DEV_LOAD_RETRY_MS = 300;
const DESKTOP_SMOKE = process.env.NEXO_DESKTOP_SMOKE === "1";
const DESKTOP_SMOKE_TIMEOUT_MS = 45_000;
const DESKTOP_CONVERSATION_ID = "desktop-default";
const DESKTOP_SMOKE_CATALOG_REQUEST_ID = "desktop-smoke-catalog";
const DESKTOP_SMOKE_SCOPE_REQUEST_ID = "desktop-smoke-scope";
const DESKTOP_SMOKE_COMMANDS_REQUEST_ID = "desktop-smoke-commands";
const DESKTOP_SMOKE_SHUTDOWN_REQUEST_ID = "desktop-smoke-shutdown";

let mainWindow: BrowserWindow | null = null;
let sidecar: Sidecar | null = null;
let rendererBridge: RendererBridge | null = null;
let ipcRegistration: IpcRegistration | null = null;
let quitting = false;
let activeWorkspace: string | null = null;

// Sube por el arbol hasta encontrar el repo root de Nexo (nexo/cli.py).
// Autodetectarlo evita depender de la profundidad exacta del bundle main.
function findRepoRoot(startDir: string): string | null {
  let dir = path.resolve(startDir);
  for (let depth = 0; depth < 8; depth += 1) {
    const hasEntrypoint = fs.existsSync(path.join(dir, "nexo", "cli.py"));
    const hasPackage = fs.existsSync(path.join(dir, "nexo"));
    if (hasEntrypoint && hasPackage) {
      return dir;
    }
    const parent = path.dirname(dir);
    if (parent === dir) {
      break;
    }
    dir = parent;
  }
  return null;
}

// Resuelve como lanzar el sidecar segun dev (python) o prod (binario empaquetado).
function resolveSpawnConfig(workspace: string | null = activeWorkspace): SpawnConfig {
  const dataRoot = app.getPath("userData");
  if (app.isPackaged) {
    // Prod: binario congelado (PyInstaller) bajo resources/bin/, por-OS.
    const binaryName = process.platform === "win32" ? "nexo-bridge.exe" : "nexo-bridge";
    const binary = path.join(process.resourcesPath, "bin", binaryName);
    return {
      mode: "binary",
      command: binary,
      args: bridgeArgsForBinary(workspace, dataRoot, DESKTOP_CONVERSATION_ID),
      // El binario (resources/bin) es de solo-lectura (Program Files / .app / AppImage);
      // el sidecar debe operar en un dir ESCRIBIBLE, no en el dir del binario.
      cwd: workspace ?? app.getPath("userData"),
      // Sin override de NEXO_ALLOW_FILE_CREDENTIALS (el sidecar hereda process.env,
      // ver sidecar.ts): el runtime falla cerrado si no hay DPAPI/keyring.
      env: {},
    };
  }

  // Dev: `python -m nexo.cli bridge` con cwd = repo root y PYTHONPATH = repo root
  // (REQUERIDO para que el hijo importe el paquete `nexo` correcto).
  const repoRoot = findRepoRoot(__dirname) ?? findRepoRoot(process.cwd());
  if (repoRoot === null) {
    return {
      mode: "python",
      command: "",
      args: [],
      cwd: process.cwd(),
      env: {},
      error: "No se encontro el repo root de Nexo (nexo/cli.py) subiendo desde el bundle.",
    };
  }

  let python = process.env.NEXO_PYTHON;
  if (!python) {
    const venvPython = process.platform === "win32"
      ? path.join(repoRoot, ".venv", "Scripts", "python.exe")
      : path.join(repoRoot, ".venv", "bin", "python");
    if (fs.existsSync(venvPython)) {
      python = venvPython;
    } else {
      python = process.platform === "win32" ? "python" : "python3";
    }
  }
  const existingPythonPath = process.env.PYTHONPATH;
  const pythonPath = existingPythonPath ? `${repoRoot}${path.delimiter}${existingPythonPath}` : repoRoot;

  return {
    mode: "python",
    command: python,
    args: bridgeArgsForPython(workspace, dataRoot, DESKTOP_CONVERSATION_ID),
    cwd: repoRoot,
    env: {
      PYTHONPATH: pythonPath,
      // Sin buffering + utf-8: NDJSON en streaming fiable (sobre todo en Windows).
      PYTHONUNBUFFERED: "1",
      PYTHONIOENCODING: "utf-8",
    },
  };
}

async function switchWorkspace(workspace: string): Promise<void> {
  activeWorkspace = workspace;
  const nextConfig = resolveSpawnConfig(activeWorkspace);
  console.info(`[nexo-main] Reiniciando sidecar para workspace=${workspace}`);
  await sidecar?.restart(nextConfig);
}

function applyChromeTheme(window: BrowserWindow | null, theme: ChromeTheme): void {
  if (!window || window.isDestroyed()) return;
  if (usesTitleBarOverlay(process.platform)) window.setTitleBarOverlay(chromeColors(theme));
  window.setBackgroundColor(chromeBackground(theme));
}

function createWindow(): BrowserWindow {
  const window = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 900,
    minHeight: 600,
    show: false,
    ...windowChromeOptions(process.platform, nativeTheme.shouldUseDarkColors),
    title: "Nexo Desktop",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });

  // La guardia global (installWebContentsGuards) ya protege este webContents:
  // solo su propio documento puede cargarse; file:/data:/blob: y cualquier otro
  // origen se bloquean y los enlaces http(s) se abren en el navegador del SO.

  window.once("ready-to-show", () => window.show());

  if (DEV_SERVER_URL === null) {
    void window.loadFile(PACKAGED_RENDERER_ENTRY);
  } else {
    loadDevUrlWithRetry(window, DEV_SERVER_URL, 0);
    window.webContents.openDevTools({ mode: "detach" });
  }

  window.on("closed", () => {
    if (window === mainWindow) {
      mainWindow = null;
    }
  });

  return window;
}

// En dev, el main puede arrancar antes que Vite: reintenta la carga del URL.
function loadDevUrlWithRetry(window: BrowserWindow, url: string, attempt: number): void {
  if (window.isDestroyed()) {
    return;
  }
  window.loadURL(url).catch((error: unknown) => {
    if (attempt < DEV_LOAD_RETRIES && !window.isDestroyed()) {
      setTimeout(() => loadDevUrlWithRetry(window, url, attempt + 1), DEV_LOAD_RETRY_MS);
    } else {
      console.error(`[nexo-main] No se pudo cargar el dev server ${url}: ${String(error)}`);
    }
  });
}

function bootstrap(): void {
  const config = resolveSpawnConfig();
  console.info(
    `[nexo-main] Sidecar (${config.mode}) protocolo=${PROTOCOL_VERSION}` +
      (config.mode === "python" ? ` cwd=${config.cwd}` : ` binario=${config.command}`),
  );

  sidecar = new Sidecar(config);
  if (DESKTOP_SMOKE) {
    runDesktopSmoke(sidecar);
    sidecar.start();
    return;
  }

  ipcRegistration = registerIpcMain(sidecar, {
    getWorkspace: () => activeWorkspace,
    setWorkspace: switchWorkspace,
    getWebContents: () => mainWindow?.webContents ?? null,
    applyChromeTheme: (theme) => applyChromeTheme(mainWindow, theme),
  });

  mainWindow = createWindow();
  rendererBridge = forwardSidecarToRenderer(sidecar, () => mainWindow?.webContents ?? null);

  // El estado y el ultimo `ready` (capabilities) se entregan al suscribirse
  // (IPC.currentState en preload), asi que arrancar el sidecar ya no compite con
  // el montaje del renderer: los eventos en vivo (turn/token/message/approval)
  // solo ocurren tras un chat del usuario, mucho despues de did-finish-load.
  sidecar.start();
}

function runDesktopSmoke(smokeSidecar: Sidecar): void {
  let settled = false;
  let activeConversationId: string | null = null;
  let shutdownRequested = false;
  let shutdownAcknowledged = false;
  let timeout: ReturnType<typeof setTimeout> | null = null;
  const finish = (code: number, message: string): void => {
    if (settled) return;
    settled = true;
    if (timeout !== null) clearTimeout(timeout);
    process.exitCode = code;
    shutdownRequested = code === 0;
    void smokeSidecar.stop(shutdownRequested ? DESKTOP_SMOKE_SHUTDOWN_REQUEST_ID : undefined).then(
      () => {
        if (code === 0 && !shutdownAcknowledged) {
          console.error("[nexo-main] DESKTOP_SMOKE_FAIL: sidecar stopped without shutdown acknowledgement");
          app.exit(1);
          return;
        }
        if (code === 0) {
          console.info(`[nexo-main] DESKTOP_SMOKE_OK: ${message}; shutdown acknowledged`);
        } else {
          console.error(`[nexo-main] DESKTOP_SMOKE_FAIL: ${message}`);
        }
        app.exit(code);
      },
      (error: unknown) => {
        console.error(`[nexo-main] DESKTOP_SMOKE_FAIL: sidecar shutdown failed: ${String(error)}`);
        app.exit(1);
      },
    );
  };

  smokeSidecar.on("state", (state) => {
    if (state === "ready") {
      smokeSidecar.send({ type: "conversation.list", id: DESKTOP_SMOKE_CATALOG_REQUEST_ID });
    }
    if (state === "down" && smokeSidecar.lastReadyEvent === null) {
      finish(1, "sidecar down before ready");
    }
  });

  smokeSidecar.on("event", (event) => {
    if (shutdownRequested && event.type === "ack" && event.id === DESKTOP_SMOKE_SHUTDOWN_REQUEST_ID) {
      shutdownAcknowledged = true;
      return;
    }
    if (settled) return;
    if (event.type === "conversation.catalog") {
      const activeId = event.active_conversation_id;
      const active = activeId === null
        ? undefined
        : event.conversations.find((conversation) => conversation.conversation_id === activeId);
      if (!activeId || !active || active.archived_at !== null) {
        finish(1, "conversation catalog has no active, non-archived conversation");
        return;
      }
      activeConversationId = activeId;
      smokeSidecar.send({
        type: "conversation.get",
        id: DESKTOP_SMOKE_SCOPE_REQUEST_ID,
        // Preserve the smoke's no-implicit-project assertion independently of
        // a persisted active conversation selected by a prior Desktop session.
        conversation_id: DESKTOP_CONVERSATION_ID,
      });
      return;
    }
    if (event.type === "conversation.scope" && event.conversation_id === DESKTOP_CONVERSATION_ID) {
      const scope = event.scope;
      const projectId = typeof scope.project_id === "string" ? scope.project_id.trim() : "";
      const primary = typeof scope.primary_working_directory === "string"
        ? scope.primary_working_directory.trim()
        : "";
      const scratch = typeof scope.scratch_directory === "string" ? scope.scratch_directory.trim() : "";
      const technicalRoot = path.resolve(app.getPath("userData"));
      if (projectId || primary) {
        finish(1, `packaged startup opened an implicit project: project_id=${projectId} primary=${primary}`);
        return;
      }
      if (!scratch || path.resolve(scratch) === technicalRoot) {
        finish(1, `packaged startup did not isolate its private scratch directory: ${scratch}`);
        return;
      }
      const commandConversationId = activeConversationId;
      if (commandConversationId === null) {
        finish(1, "conversation scope arrived before the active catalog was established");
        return;
      }
      smokeSidecar.send({
        type: "commands.list",
        id: DESKTOP_SMOKE_COMMANDS_REQUEST_ID,
        conversation_id: commandConversationId,
      });
      return;
    }
    if (event.type === "commands.catalog" && activeConversationId !== null && event.conversation_id === activeConversationId) {
      const validCommands = event.commands.length > 0 && event.commands.every(
        (command) => typeof command.name === "string" && command.name.trim().length > 0,
      );
      if (!validCommands) {
        finish(1, "active conversation returned an empty or malformed command catalog");
        return;
      }
      finish(0, `active catalog=${activeConversationId}; commands=${event.commands.length}; private scratch isolated`);
    }
  });

  timeout = setTimeout(() => {
    finish(1, "timeout waiting for active catalog, conversation scope, and commands");
  }, DESKTOP_SMOKE_TIMEOUT_MS);
}

// Instancia unica: evita lanzar varios sidecars si se abre la app dos veces.
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) {
        mainWindow.restore();
      }
      mainWindow.focus();
    }
  });

  void app.whenReady().then(() => {
    // La sesion solo existe tras `ready`; antes de crear la ventana.
    installPermissionGuards(RENDERER_ORIGIN);
    bootstrap();

    app.on("activate", () => {
      // El reenvio usa `() => mainWindow?.webContents`, asi que reasignar
      // mainWindow basta para que apunte a la ventana nueva; el estado vigente
      // llega por la costura de suscripcion del preload.
      if (BrowserWindow.getAllWindows().length === 0) {
        mainWindow = createWindow();
      }
    });
  });
}

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

// Apagado limpio: drena el sidecar (shutdown -> SIGTERM -> kill) antes de salir,
// para no dejar procesos huerfanos.
app.on("before-quit", (event) => {
  if (quitting || sidecar === null) {
    return;
  }
  event.preventDefault();
  quitting = true;
  const pending = sidecar;
  rendererBridge?.dispose();
  ipcRegistration?.dispose();
  void pending.stop().finally(() => {
    app.quit();
  });
});
