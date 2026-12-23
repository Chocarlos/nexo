// Setup global de vitest (vite.config.ts > test.setupFiles), igual en Windows, Linux y CI.
// jsdom no implementa CSS.escape y react-aria lo usa para localizar items de colecciones
// (menus, tabs, segmentados). Polyfill fiel al algoritmo de CSSOM (serialize an identifier),
// escrito solo con ASCII. No pisa una implementacion nativa ni toca los tests de entorno node.

export function cssEscape(value: string): string {
  const text = String(value);
  const first = text.charCodeAt(0);
  let result = "";
  for (let index = 0; index < text.length; index += 1) {
    const unit = text.charCodeAt(index);
    if (unit === 0x0000) {
      result += "�";
    } else if (
      (unit >= 0x0001 && unit <= 0x001f) ||
      unit === 0x007f ||
      (index === 0 && unit >= 0x0030 && unit <= 0x0039) ||
      (index === 1 && unit >= 0x0030 && unit <= 0x0039 && first === 0x002d)
    ) {
      result += `\\${unit.toString(16)} `;
    } else if (index === 0 && text.length === 1 && unit === 0x002d) {
      result += `\\${text.charAt(index)}`;
    } else if (
      unit >= 0x0080 ||
      unit === 0x002d ||
      unit === 0x005f ||
      (unit >= 0x0030 && unit <= 0x0039) ||
      (unit >= 0x0041 && unit <= 0x005a) ||
      (unit >= 0x0061 && unit <= 0x007a)
    ) {
      result += text.charAt(index);
    } else {
      result += `\\${text.charAt(index)}`;
    }
  }
  return result;
}

// Sin animaciones en los tests unitarios: las primitivas de design/motion.tsx pintan
// elementos planos y el DOM cambia de forma sincrona (motion.test.tsx las reactiva).
(globalThis as { __nexoNoMotion?: boolean }).__nexoNoMotion = true;

if (typeof window !== "undefined") {
  // Idioma fijo: los textos de i18n no dependen del sistema operativo donde corre la CI.
  Object.defineProperty(globalThis.navigator, "language", { value: "es-ES", configurable: true });
  Object.defineProperty(globalThis.navigator, "languages", { value: ["es-ES", "es"], configurable: true });
  const scope = globalThis as { CSS?: { escape?: (value: string) => string } };
  const css = scope.CSS ?? {};
  if (typeof css.escape !== "function") css.escape = cssEscape;
  scope.CSS = css;
}
