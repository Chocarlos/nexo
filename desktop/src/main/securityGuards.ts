// Cableado de la politica de navigationPolicy.ts a Electron.
//
// La guardia se registra en `web-contents-created`, asi que cubre TODO
// webContents (ventana principal, DevTools y cualquiera futuro), no solo la
// ventana que crea main.ts.

import { app, session, shell, type Session, type WebContents } from "electron";

import {
  decideNavigation,
  decideWindowOpen,
  isWebPermissionGranted,
  type RendererOrigin,
} from "./navigationPolicy";

function openInSystemBrowser(url: string | null): void {
  if (url === null) {
    return;
  }
  shell.openExternal(url).catch((error: unknown) => {
    console.warn(`[nexo-main] No se pudo abrir el enlace en el navegador del sistema: ${String(error)}`);
  });
}

/** Aplica la politica de ventanas nuevas, navegacion y webviews a un webContents. */
export function guardWebContents(contents: WebContents, origin: RendererOrigin): void {
  contents.setWindowOpenHandler(({ url }) => {
    openInSystemBrowser(decideWindowOpen(url).openExternal);
    return { action: "deny" };
  });
  const guardNavigation = (event: { readonly url: string; preventDefault(): void }): void => {
    const decision = decideNavigation(event.url, origin);
    if (decision.allow) {
      return;
    }
    event.preventDefault();
    openInSystemBrowser(decision.openExternal);
  };
  contents.on("will-navigate", guardNavigation);
  contents.on("will-redirect", guardNavigation);
  contents.on("will-attach-webview", (event) => event.preventDefault());
}

/** Registra la guardia para cada webContents; llamar antes de crear ventanas. */
export function installWebContentsGuards(origin: RendererOrigin): void {
  app.on("web-contents-created", (_event, contents) => guardWebContents(contents, origin));
}

/** Permisos web denegados por defecto (salvo copiar desde la app), coherentes entre request y check. */
export function installPermissionGuards(origin: RendererOrigin, target: Session = session.defaultSession): void {
  target.setPermissionRequestHandler((_contents, permission, callback, details) => {
    callback(isWebPermissionGranted(permission, details.requestingUrl, origin));
  });
  target.setPermissionCheckHandler((_contents, permission, _requestingOrigin, details) =>
    isWebPermissionGranted(permission, details.requestingUrl, origin));
}
