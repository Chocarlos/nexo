import { describe, expect, it } from "vitest";
import { i18n } from "./index";

export const TYPICAL_UNACCENTED_WORDS = [
  "conversacion",
  "aprobacion",
  "mision",
  "configuracion",
  "sesion",
  "informacion",
  "accion",
  "version",
  "ejecucion",
  "cancelacion",
  "operacion",
  "seccion",
  "resolucion",
  "descripcion",
  "aplicacion",
  "confirmacion",
  "seleccion",
  "atencion",
  "peticion",
  "reversion",
  "conexion",
  "modificacion",
  "autenticacion",
  "decision",
  "notificacion",
  "posicion",
  "direccion",
  "reparacion",
  "restauracion",
  "interrupcion",
  "actualizacion",
  "revision",
  "conclusion",
  "division",
  "emision",
  "expansion",
  "extension",
  "arbol",
  "linea",
  "codigo",
  "parrafo",
  "rapido",
  "metodo",
  "numero",
  "ultimo",
] as const;

export function collectStrings(obj: unknown, prefix = ""): Array<{ path: string; text: string }> {
  if (typeof obj === "string") {
    return [{ path: prefix, text: obj }];
  }
  if (!obj || typeof obj !== "object") {
    return [];
  }
  return Object.entries(obj as Record<string, unknown>).flatMap(([key, child]) =>
    collectStrings(child, prefix ? `${prefix}.${key}` : key),
  );
}

export function stripInterpolation(text: string): string {
  return text.replace(/\{\{[^}]*\}\}/g, "");
}

export function findUnaccentedWords(text: string): string[] {
  const clean = stripInterpolation(text);
  const found: string[] = [];
  for (const word of TYPICAL_UNACCENTED_WORDS) {
    const pattern = new RegExp(`\\b${word}\\b`, "i");
    if (pattern.test(clean)) {
      found.push(word);
    }
  }
  return found;
}

/** Cuenta las apariciones de un caracter (para emparejar ¿…? y ¡…! en textos con varias frases). */
export function countChar(text: string, char: string): number {
  return text.split(char).length - 1;
}

// Se auditan TODOS los archivos de recursos, esten o no registrados ya en AREAS
// (un area nueva que aun no se registro tambien debe cumplir el estilo).
const RESOURCE_MODULES = import.meta.glob<Record<string, { es: unknown; en: unknown }>>("./resources/*.ts", { eager: true });
const AREA_RESOURCES = Object.entries(RESOURCE_MODULES).flatMap(([file, module]) =>
  Object.entries(module).map(([area, resources]) => ({ file, area, resources })));

describe("i18n estilo y ortografía", () => {
  const esStrings = AREA_RESOURCES.flatMap(({ area, resources }) => collectStrings(resources.es, area));
  const enStrings = AREA_RESOURCES.flatMap(({ area, resources }) => collectStrings(resources.en, area));

  it("audita todas las areas registradas en i18n (y ninguna queda fuera de la auditoria)", () => {
    const audited = new Set(AREA_RESOURCES.map(({ area }) => area));
    const registered = Object.keys(i18n.getDataByLanguage("es") ?? {});
    expect(registered.length).toBeGreaterThan(0);
    for (const area of registered) expect(audited.has(area), `area ${area} sin auditar`).toBe(true);
  });

  it("ningún texto en español contiene palabras típicas sin tilde", () => {
    const violations: string[] = [];

    for (const { path, text } of esStrings) {
      const unaccented = findUnaccentedWords(text);
      if (unaccented.length > 0) {
        violations.push(`${path}: contiene [${unaccented.join(", ")}] sin tilde en «${text}»`);
      }
    }

    expect(violations, `Palabras sin tilde encontradas:\n${violations.join("\n")}`).toEqual([]);
  });

  it("ningún texto en español o inglés usa tres puntos ASCII '...' en vez de '…'", () => {
    const violations: string[] = [];

    for (const { path, text } of [...esStrings, ...enStrings]) {
      if (text.includes("...")) {
        violations.push(`${path}: usa '...' en vez de '…' en «${text}»`);
      }
    }

    expect(violations, `Puntos suspensivos ASCII encontrados:\n${violations.join("\n")}`).toEqual([]);
  });

  it("las preguntas en español incluyen signo de apertura ¿", () => {
    const violations: string[] = [];

    for (const { path, text } of esStrings) {
      const clean = stripInterpolation(text);
      if (countChar(clean, "?") > countChar(clean, "¿")) {
        violations.push(`${path}: falta '¿' en «${text}»`);
      }
    }

    expect(violations, `Preguntas sin signo de apertura encontradas:\n${violations.join("\n")}`).toEqual([]);
  });

  it("los signos de exclamación en español incluyen signo de apertura ¡", () => {
    const violations: string[] = [];

    for (const { path, text } of esStrings) {
      const clean = stripInterpolation(text);
      if (countChar(clean, "!") > countChar(clean, "¡")) {
        violations.push(`${path}: falta '¡' en «${text}»`);
      }
    }

    expect(violations, `Exclamaciones sin signo de apertura encontradas:\n${violations.join("\n")}`).toEqual([]);
  });

  it("el validador detecta correctamente palabras sin tilde y tres puntos ASCII", () => {
    expect(findUnaccentedWords("Esta conversacion necesita aprobacion")).toEqual(["conversacion", "aprobacion"]);
    expect(findUnaccentedWords("La mision de configuracion de la sesion")).toEqual(["mision", "configuracion", "sesion"]);
    expect(findUnaccentedWords("Falta informacion sobre la accion y version de ejecucion")).toEqual([
      "informacion",
      "accion",
      "version",
      "ejecucion",
    ]);
    // Las variables interpoladas no deben provocar falsos positivos
    expect(findUnaccentedWords("Protocolo incompatible ({{version}})")).toEqual([]);
    // Con tilde no debe fallar
    expect(findUnaccentedWords("Esta conversación tiene aprobación, misión y configuración")).toEqual([]);
    // Plurales y derivados no son la palabra sin tilde
    expect(findUnaccentedWords("Conversaciones y aprobaciones")).toEqual([]);
    // Dos preguntas exigen dos signos de apertura
    expect(countChar("¿Uno? Dos?", "?") > countChar("¿Uno? Dos?", "¿")).toBe(true);
    expect(countChar("¿Uno? ¿Dos?", "?") > countChar("¿Uno? ¿Dos?", "¿")).toBe(false);
  });

  it("mantiene consistencia de términos clave y evita anglicismos o nombres internos indebidos", () => {
    const violations: string[] = [];

    for (const { path, text } of esStrings) {
      // En español siempre se usa «conversación», nunca «chat» ni «hilo»
      if (/\b(chat|chats|hilo|hilos)\b/i.test(text)) {
        violations.push(`${path}: usa término no permitido en vez de «conversación»: «${text}»`);
      }
      // Sin fugas de valores indefinidos ni nombres de objetos
      if (/undefined|null|\[object\s+Object\]/i.test(text)) {
        violations.push(`${path}: contiene posible fuga interna: «${text}»`);
      }
    }

    expect(violations, `Inconsistencias de términos encontradas:\n${violations.join("\n")}`).toEqual([]);
  });
});
