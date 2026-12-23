// Violaciones axe serious/critical CONOCIDAS (regla + selector) por pantalla y tema.
// Tras la pasada de accesibilidad del 08-10-2026 la lista esta vacia: cualquier violacion
// nueva rompe la suite. Si algun dia hay que aceptar una, anadela aqui con su causa.
export type AxeScreen = "inicio" | "conversacion-plan" | "bandeja" | "ajustes-apariencia" | "paleta";

export const KNOWN_AXE: Record<"light" | "dark", Record<AxeScreen, readonly string[]>> = {
  light: { inicio: [], "conversacion-plan": [], bandeja: [], "ajustes-apariencia": [], paleta: [] },
  dark: { inicio: [], "conversacion-plan": [], bandeja: [], "ajustes-apariencia": [], paleta: [] },
};
