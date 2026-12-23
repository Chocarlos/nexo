// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  appFileRendererOrigin,
  decideNavigation,
  decideWindowOpen,
  devServerRendererOrigin,
  externalBrowserUrl,
  isRendererDocumentUrl,
  isWebPermissionGranted,
} from "./navigationPolicy";

const WIN_ENTRY = "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/index.html";
const POSIX_ENTRY = "file:///opt/Nexo%20Desktop/resources/app.asar/dist/index.html";

const dev = devServerRendererOrigin("http://localhost:5173");
const packagedWin = appFileRendererOrigin(WIN_ENTRY, "win32");
const packagedPosix = appFileRendererOrigin(POSIX_ENTRY, "linux");

// Esquemas que reejecutarian el preload con contenido ajeno o lanzarian
// manejadores del sistema: nunca se cargan ni se abren fuera.
const NEVER_EXTERNAL = [
  "file:///C:/Windows/win.ini",
  "FILE:///C:/Windows/win.ini",
  "javascript:alert(1)",
  "JaVaScRiPt:alert(1)",
  "data:text/html,<script>alert(1)</script>",
  "blob:http://localhost:5173/6f6e7d3a-0000-4000-8000-000000000000",
  "about:blank",
  "vbscript:msgbox(1)",
  "mailto:alguien@example.com",
  "ms-settings:privacy",
  "chrome://settings",
  "devtools://devtools/bundled/devtools_app.html",
  "",
  "no es una url",
];

describe("devServerRendererOrigin", () => {
  it("acepta el dev server HTTP de loopback y normaliza el origen", () => {
    expect(dev).toEqual({ kind: "dev-server", origin: "http://localhost:5173" });
    expect(devServerRendererOrigin("http://127.0.0.1:4173/")).toEqual({
      kind: "dev-server",
      origin: "http://127.0.0.1:4173",
    });
    expect(devServerRendererOrigin("http://[::1]:5173")).toEqual({ kind: "dev-server", origin: "http://[::1]:5173" });
  });

  it.each([
    "https://localhost:5173",
    "http://example.com:5173",
    "http://localhost.example.com:5173",
    "http://0.0.0.0:5173",
    "http://user:secret@localhost:5173",
    "file:///C:/app/index.html",
    "",
  ])("rechaza un origen que no es loopback HTTP: %s", (url) => {
    expect(() => devServerRendererOrigin(url)).toThrow(/loopback/u);
  });
});

describe("appFileRendererOrigin", () => {
  it("ignora mayusculas solo en Windows", () => {
    expect(packagedWin).toEqual({
      kind: "app-file",
      entryPath: "/c:/program files/nexo desktop/resources/app.asar/dist/index.html",
      caseInsensitive: true,
    });
    expect(packagedPosix).toEqual({
      kind: "app-file",
      entryPath: "/opt/Nexo Desktop/resources/app.asar/dist/index.html",
      caseInsensitive: false,
    });
  });

  it.each([
    "http://localhost:5173/index.html",
    "file://servidor/compartido/index.html",
    "no es una url",
    "file:///C:/app/%E0%A4%A",
  ])("rechaza un documento empaquetado que no es file:// local: %s", (url) => {
    expect(() => appFileRendererOrigin(url, "win32")).toThrow(/file:\/\//u);
  });
});

describe("decideNavigation en desarrollo", () => {
  it.each([
    "http://localhost:5173",
    "http://localhost:5173/",
    "http://localhost:5173/src/renderer/main.tsx?t=123#x",
    "HTTP://LOCALHOST:5173/",
  ])("permite el propio dev server: %s", (url) => {
    expect(decideNavigation(url, dev)).toEqual({ allow: true });
  });

  it.each([
    ["http://127.0.0.1:5173/", "http://127.0.0.1:5173/"],
    ["http://localhost:5174/", "http://localhost:5174/"],
    ["https://localhost:5173/", "https://localhost:5173/"],
    ["http://localhost/", "http://localhost/"],
    ["https://example.com/docs", "https://example.com/docs"],
    ["http://user:secret@localhost:5173/", "http://user:secret@localhost:5173/"],
  ])("bloquea otro origen y solo lo abre fuera si es http(s): %s", (url, external) => {
    expect(decideNavigation(url, dev)).toEqual({ allow: false, openExternal: external });
  });

  it.each(NEVER_EXTERNAL)("bloquea sin abrir nada fuera: %s", (url) => {
    expect(decideNavigation(url, dev)).toEqual({ allow: false, openExternal: null });
  });
});

describe("decideNavigation empaquetado", () => {
  it.each([
    WIN_ENTRY,
    `${WIN_ENTRY}#/conversacion`,
    `${WIN_ENTRY}?recarga=1`,
    "file:///C:/Program Files/Nexo Desktop/resources/app.asar/dist/index.html",
    "file://localhost/C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/index.html",
    "FILE:///c:/PROGRAM%20FILES/nexo%20desktop/RESOURCES/APP.ASAR/DIST/INDEX.HTML",
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/assets/../index.html",
  ])("permite solo el documento de la app (Windows): %s", (url) => {
    expect(decideNavigation(url, packagedWin)).toEqual({ allow: true });
  });

  it.each([
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/assets/index.js",
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/index.html.evil",
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/assets/..%2Findex.html",
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app/dist/index.html",
    "file:///D:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/index.html",
    "file://atacante/compartido/resources/app.asar/dist/index.html",
    "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/%E0%A4%A",
    ...NEVER_EXTERNAL,
  ])("bloquea cualquier otro documento sin abrirlo fuera: %s", (url) => {
    expect(decideNavigation(url, packagedWin)).toEqual({ allow: false, openExternal: null });
  });

  it("abre en el navegador del sistema los enlaces http(s) normalizados", () => {
    expect(decideNavigation("https://example.com/a b", packagedWin)).toEqual({
      allow: false,
      openExternal: "https://example.com/a%20b",
    });
    expect(decideNavigation("HTTP://Example.COM", packagedWin)).toEqual({
      allow: false,
      openExternal: "http://example.com/",
    });
  });

  it("distingue mayusculas fuera de Windows", () => {
    expect(isRendererDocumentUrl(POSIX_ENTRY, packagedPosix)).toBe(true);
    expect(isRendererDocumentUrl(`${POSIX_ENTRY}#/x`, packagedPosix)).toBe(true);
    expect(isRendererDocumentUrl(POSIX_ENTRY.replace("dist", "DIST"), packagedPosix)).toBe(false);
  });

  it("no confunde el dev server con el paquete ni al reves", () => {
    expect(isRendererDocumentUrl("http://localhost:5173/", packagedWin)).toBe(false);
    expect(isRendererDocumentUrl(WIN_ENTRY, dev)).toBe(false);
  });
});

describe("decideWindowOpen", () => {
  it.each([
    ["https://example.com/a b", "https://example.com/a%20b"],
    ["HTTPS://EXAMPLE.COM", "https://example.com/"],
    ["http://localhost:5173/", "http://localhost:5173/"],
  ])("nunca crea ventanas; http(s) va al navegador del sistema: %s", (url, external) => {
    expect(decideWindowOpen(url)).toEqual({ openExternal: external });
  });

  it.each([...NEVER_EXTERNAL, WIN_ENTRY])("no abre fuera esquemas que no son http(s): %s", (url) => {
    expect(decideWindowOpen(url)).toEqual({ openExternal: null });
  });
});

describe("externalBrowserUrl", () => {
  it("solo admite http y https", () => {
    expect(externalBrowserUrl("https://example.com")).toBe("https://example.com/");
    expect(externalBrowserUrl("ftp://example.com/archivo")).toBeNull();
    expect(externalBrowserUrl("https:")).toBeNull();
  });
});

describe("isWebPermissionGranted", () => {
  it.each([
    "media",
    "display-capture",
    "geolocation",
    "notifications",
    "clipboard-read",
    "openExternal",
    "fullscreen",
    "pointerLock",
    "keyboardLock",
    "midi",
    "midiSysex",
    "hid",
    "serial",
    "usb",
    "fileSystem",
    "storage-access",
    "window-management",
    "unknown",
    "",
  ])("deniega por defecto, incluso al documento de la app: %s", (permission) => {
    expect(isWebPermissionGranted(permission, WIN_ENTRY, packagedWin)).toBe(false);
    expect(isWebPermissionGranted(permission, "http://localhost:5173/", dev)).toBe(false);
  });

  it.each([
    [WIN_ENTRY, packagedWin],
    [`${WIN_ENTRY}#/conversacion`, packagedWin],
    ["http://localhost:5173/", dev],
  ] as const)("concede la escritura saneada del portapapeles al documento de la app: %s", (url, origin) => {
    expect(isWebPermissionGranted("clipboard-sanitized-write", url, origin)).toBe(true);
  });

  it.each([
    ["file:///C:/Windows/win.ini", packagedWin],
    ["file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/assets/index.js", packagedWin],
    ["data:text/html,<script>1</script>", packagedWin],
    ["http://127.0.0.1:5173/", dev],
    ["blob:http://localhost:5173/x", dev],
    [WIN_ENTRY, dev],
    ["", packagedWin],
    [undefined, packagedWin],
  ] as const)("deniega la escritura del portapapeles fuera del documento de la app: %s", (url, origin) => {
    expect(isWebPermissionGranted("clipboard-sanitized-write", url, origin)).toBe(false);
  });
});
