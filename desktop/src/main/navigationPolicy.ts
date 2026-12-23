// Politica de navegacion, ventanas nuevas y permisos web del proceso main.
//
// Funciones puras (sin Electron) para poder probarlas con vitest; el cableado a
// los eventos de Electron vive en securityGuards.ts.
//
// Modelo de amenaza: todo documento cargado en una ventana recibe el preload
// privilegiado (window.nexo), que conduce al agente. Por eso solo el documento
// de la propia app puede cargarse: el dev server de loopback en desarrollo o
// dist/index.html dentro del paquete. La app es una SPA: no necesita navegar
// entre documentos, abrir ventanas, adjuntar <webview> ni conceder permisos
// web. Los enlaces http(s) (por ejemplo del modelo) se abren en el navegador
// del sistema y nunca dentro de la app.

import { isLoopbackHostname } from "./devRendererUrl";

/** Origen permitido para el documento del renderer. */
export type RendererOrigin =
  | {
      readonly kind: "dev-server";
      /** Origen WHATWG (`http://host:puerto`) del dev server de loopback. */
      readonly origin: string;
    }
  | {
      readonly kind: "app-file";
      /** Ruta decodificada de dist/index.html; en minusculas si `caseInsensitive`. */
      readonly entryPath: string;
      /** Windows: el sistema de ficheros no distingue mayusculas. */
      readonly caseInsensitive: boolean;
    };

export type NavigationDecision =
  | { readonly allow: true }
  | {
      readonly allow: false;
      /** URL http(s) normalizada que se abre fuera de la app, o null si ninguna. */
      readonly openExternal: string | null;
    };

function parseUrl(rawUrl: string): URL | null {
  try {
    return new URL(rawUrl);
  } catch {
    return null;
  }
}

function decodedPathname(parsed: URL): string | null {
  try {
    return decodeURIComponent(parsed.pathname);
  } catch {
    // Escapes invalidos: nunca equivalen al documento de la app.
    return null;
  }
}

function hasCredentials(parsed: URL): boolean {
  return parsed.username !== "" || parsed.password !== "";
}

/** Origen del renderer de desarrollo: solo HTTP de loopback sin credenciales. */
export function devServerRendererOrigin(rendererUrl: string): RendererOrigin {
  const parsed = parseUrl(rendererUrl);
  if (
    parsed === null
    || parsed.protocol !== "http:"
    || !isLoopbackHostname(parsed.hostname)
    || hasCredentials(parsed)
  ) {
    throw new Error("El renderer de desarrollo solo puede servirse por HTTP de loopback.");
  }
  return { kind: "dev-server", origin: parsed.origin };
}

/**
 * Origen del renderer empaquetado: la URL file:// local de dist/index.html.
 * `platform` decide si la comparacion de rutas ignora mayusculas (win32).
 */
export function appFileRendererOrigin(entryFileUrl: string, platform: string): RendererOrigin {
  const parsed = parseUrl(entryFileUrl);
  const entryPath = parsed === null ? null : decodedPathname(parsed);
  if (parsed === null || parsed.protocol !== "file:" || parsed.host !== "" || entryPath === null) {
    throw new Error("El renderer empaquetado debe cargarse desde una URL file:// local.");
  }
  const caseInsensitive = platform === "win32";
  return {
    kind: "app-file",
    entryPath: caseInsensitive ? entryPath.toLowerCase() : entryPath,
    caseInsensitive,
  };
}

/** True solo si la URL es el documento de la app (ignora query y fragmento). */
export function isRendererDocumentUrl(rawUrl: string, origin: RendererOrigin): boolean {
  const parsed = parseUrl(rawUrl);
  if (parsed === null || hasCredentials(parsed)) {
    return false;
  }
  if (origin.kind === "dev-server") {
    // El protocolo se compara aparte: el origen WHATWG de `blob:http://...` es
    // el de su URL interna y no debe heredar el permiso del dev server.
    return parsed.protocol === "http:" && parsed.origin === origin.origin;
  }
  if (parsed.protocol !== "file:" || parsed.host !== "") {
    return false;
  }
  const candidate = decodedPathname(parsed);
  if (candidate === null) {
    return false;
  }
  return (origin.caseInsensitive ? candidate.toLowerCase() : candidate) === origin.entryPath;
}

/** URL normalizada que puede abrirse en el navegador del sistema (solo http/https). */
export function externalBrowserUrl(rawUrl: string): string | null {
  const parsed = parseUrl(rawUrl);
  if (parsed === null || (parsed.protocol !== "http:" && parsed.protocol !== "https:")) {
    return null;
  }
  return parsed.href;
}

/** will-navigate / will-redirect: solo el documento de la app se carga dentro. */
export function decideNavigation(rawUrl: string, origin: RendererOrigin): NavigationDecision {
  if (isRendererDocumentUrl(rawUrl, origin)) {
    return { allow: true };
  }
  return { allow: false, openExternal: externalBrowserUrl(rawUrl) };
}

/** window.open / target=_blank: nunca crea ventanas; http(s) va al navegador. */
export function decideWindowOpen(rawUrl: string): { readonly openExternal: string | null } {
  return { openExternal: externalBrowserUrl(rawUrl) };
}

/** Permisos que solo se conceden al propio documento de la app. */
const APP_DOCUMENT_PERMISSIONS: ReadonlySet<string> = new Set([
  // navigator.clipboard.writeText del boton "copiar" de los bloques de codigo:
  // escritura saneada, sin lectura del portapapeles.
  "clipboard-sanitized-write",
]);

/**
 * Permisos web (request y check comparten politica): todo se deniega salvo la
 * escritura saneada del portapapeles pedida por el documento de la app (misma
 * regla de origen/ruta que la navegacion). Sin URL solicitante, se deniega.
 */
export function isWebPermissionGranted(
  permission: string,
  requestingUrl: string | undefined,
  origin: RendererOrigin,
): boolean {
  return APP_DOCUMENT_PERMISSIONS.has(permission)
    && requestingUrl !== undefined
    && isRendererDocumentUrl(requestingUrl, origin);
}
