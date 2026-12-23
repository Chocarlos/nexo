// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";

type Listener = (...args: unknown[]) => void;

const electronMock = vi.hoisted(() => {
  const appListeners = new Map<string, Listener[]>();
  return {
    appListeners,
    app: {
      on: (event: string, listener: Listener) => {
        appListeners.set(event, [...(appListeners.get(event) ?? []), listener]);
      },
    },
    shell: { openExternal: vi.fn(async (_url: string) => undefined) },
    session: { defaultSession: null as unknown },
  };
});

vi.mock("electron", () => ({
  app: electronMock.app,
  shell: electronMock.shell,
  session: electronMock.session,
}));

import { appFileRendererOrigin, devServerRendererOrigin } from "./navigationPolicy";
import { guardWebContents, installPermissionGuards, installWebContentsGuards } from "./securityGuards";

const WIN_ENTRY = "file:///C:/Program%20Files/Nexo%20Desktop/resources/app.asar/dist/index.html";

class FakeWebContents {
  readonly listeners = new Map<string, Listener[]>();
  windowOpenHandler: ((details: { url: string }) => { action: string }) | null = null;

  setWindowOpenHandler(handler: (details: { url: string }) => { action: string }): void {
    this.windowOpenHandler = handler;
  }

  on(event: string, listener: Listener): this {
    this.listeners.set(event, [...(this.listeners.get(event) ?? []), listener]);
    return this;
  }

  /** Emite un evento cancelable y devuelve si algun listener lo cancelo. */
  emitCancelable(event: string, url = ""): boolean {
    let prevented = false;
    const details = { url, preventDefault: () => { prevented = true; } };
    for (const listener of this.listeners.get(event) ?? []) listener(details);
    return prevented;
  }
}

function guarded(origin = appFileRendererOrigin(WIN_ENTRY, "win32")): FakeWebContents {
  const contents = new FakeWebContents();
  guardWebContents(contents as never, origin);
  return contents;
}

beforeEach(() => {
  electronMock.shell.openExternal.mockClear();
  electronMock.appListeners.clear();
});

describe("guardWebContents", () => {
  it("deniega toda ventana nueva y solo abre fuera los enlaces http(s)", () => {
    const contents = guarded();

    expect(contents.windowOpenHandler?.({ url: "https://example.com/a b" })).toEqual({ action: "deny" });
    expect(contents.windowOpenHandler?.({ url: "javascript:alert(1)" })).toEqual({ action: "deny" });
    expect(contents.windowOpenHandler?.({ url: WIN_ENTRY })).toEqual({ action: "deny" });

    expect(electronMock.shell.openExternal.mock.calls).toEqual([["https://example.com/a%20b"]]);
  });

  it.each(["will-navigate", "will-redirect"])("%s solo deja pasar el documento de la app", (event) => {
    const contents = guarded();

    expect(contents.emitCancelable(event, `${WIN_ENTRY}#/x`)).toBe(false);
    expect(contents.emitCancelable(event, "file:///C:/Windows/win.ini")).toBe(true);
    expect(contents.emitCancelable(event, "data:text/html,<script>alert(1)</script>")).toBe(true);
    expect(contents.emitCancelable(event, "https://example.com/")).toBe(true);

    expect(electronMock.shell.openExternal.mock.calls).toEqual([["https://example.com/"]]);
  });

  it("en desarrollo solo permite el origen del dev server de loopback", () => {
    const contents = guarded(devServerRendererOrigin("http://localhost:5173"));

    expect(contents.emitCancelable("will-navigate", "http://localhost:5173/")).toBe(false);
    expect(contents.emitCancelable("will-navigate", "http://127.0.0.1:5173/")).toBe(true);
    expect(contents.emitCancelable("will-navigate", "blob:http://localhost:5173/x")).toBe(true);
  });

  it("impide adjuntar webviews", () => {
    expect(guarded().emitCancelable("will-attach-webview")).toBe(true);
  });

  it("un error del navegador del sistema no rompe la guardia", async () => {
    electronMock.shell.openExternal.mockRejectedValueOnce(new Error("sin navegador"));
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const contents = guarded();

    expect(contents.emitCancelable("will-navigate", "https://example.com/")).toBe(true);
    await vi.waitFor(() => expect(warn).toHaveBeenCalledWith(expect.stringContaining("sin navegador")));
    warn.mockRestore();
  });
});

describe("installWebContentsGuards", () => {
  it("protege cada webContents que se crea, no solo la ventana principal", () => {
    installWebContentsGuards(appFileRendererOrigin(WIN_ENTRY, "win32"));
    const listeners = electronMock.appListeners.get("web-contents-created") ?? [];
    expect(listeners).toHaveLength(1);

    const first = new FakeWebContents();
    const second = new FakeWebContents();
    listeners[0]?.({}, first);
    listeners[0]?.({}, second);

    for (const contents of [first, second]) {
      expect(contents.windowOpenHandler).not.toBeNull();
      expect(contents.emitCancelable("will-navigate", "file:///C:/Windows/win.ini")).toBe(true);
      expect(contents.emitCancelable("will-redirect", "file:///C:/Windows/win.ini")).toBe(true);
      expect(contents.emitCancelable("will-attach-webview")).toBe(true);
    }
  });
});

describe("installPermissionGuards", () => {
  it("request y check comparten politica: solo copiar desde el documento de la app", () => {
    type Details = { requestingUrl?: string };
    let requestHandler: ((contents: unknown, permission: string, callback: (granted: boolean) => void, details: Details) => void) | null = null;
    let checkHandler: ((contents: unknown, permission: string, origin: string, details: Details) => boolean) | null = null;
    const fakeSession = {
      setPermissionRequestHandler: (handler: typeof requestHandler) => { requestHandler = handler; },
      setPermissionCheckHandler: (handler: typeof checkHandler) => { checkHandler = handler; },
    };

    installPermissionGuards(appFileRendererOrigin(WIN_ENTRY, "win32"), fakeSession as never);

    const decide = (permission: string, requestingUrl?: string): [boolean, boolean] => {
      const callback = vi.fn();
      requestHandler!(null, permission, callback, { requestingUrl });
      return [callback.mock.calls[0]?.[0] as boolean, checkHandler!(null, permission, "file:///", { requestingUrl })];
    };
    for (const permission of ["media", "clipboard-read", "notifications", "openExternal", "geolocation"]) {
      expect(decide(permission, WIN_ENTRY)).toEqual([false, false]);
    }
    expect(decide("clipboard-sanitized-write", WIN_ENTRY)).toEqual([true, true]);
    expect(decide("clipboard-sanitized-write", "file:///C:/Windows/win.ini")).toEqual([false, false]);
    expect(decide("clipboard-sanitized-write")).toEqual([false, false]);
  });
});
