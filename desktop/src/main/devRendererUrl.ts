const DEFAULT_DEV_RENDERER_URL = "http://localhost:5173";

export function isLoopbackHostname(hostname: string): boolean {
  return hostname === "localhost"
    || hostname === "[::1]"
    || /^127(?:\.\d{1,3}){3}$/u.test(hostname);
}

/**
 * El renderer de desarrollo recibe el bridge privilegiado del preload, por lo
 * que cualquier override de entorno debe permanecer en la maquina local.
 */
export function resolveDevRendererUrl(override: string | undefined): string {
  if (override === undefined) {
    return DEFAULT_DEV_RENDERER_URL;
  }
  if (override.length === 0 || override !== override.trim()) {
    throw new Error("NEXO_RENDERER_URL debe ser una URL HTTP de loopback sin espacios.");
  }

  let parsed: URL;
  try {
    parsed = new URL(override);
  } catch {
    throw new Error("NEXO_RENDERER_URL debe ser una URL HTTP absoluta de loopback.");
  }

  if (
    parsed.protocol !== "http:"
    || !isLoopbackHostname(parsed.hostname)
    || parsed.username !== ""
    || parsed.password !== ""
  ) {
    throw new Error(
      "NEXO_RENDERER_URL solo admite HTTP en localhost, 127.0.0.0/8 o ::1, sin credenciales.",
    );
  }
  return override;
}
