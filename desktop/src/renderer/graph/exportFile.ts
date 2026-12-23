// Descarga local de un objeto como JSON (exportar subgrafo). No sale nada de la maquina:
// se crea un Blob en el renderer y se dispara una descarga con un enlace temporal.
export function safeFileName(text: string): string {
  const clean = text.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);
  return clean || "grafo";
}

export function downloadJson(filename: string, data: unknown): boolean {
  try {
    if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return false;
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = "noopener";
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    // Se captura la funcion ahora: el revoke diferido no puede lanzar fuera del try si el
    // entorno la retira despues (o no la tiene).
    const revoke = typeof URL.revokeObjectURL === "function" ? URL.revokeObjectURL.bind(URL) : null;
    if (revoke) window.setTimeout(() => { try { revoke(url); } catch { /* sin efecto */ } }, 1000);
    return true;
  } catch {
    return false;
  }
}
