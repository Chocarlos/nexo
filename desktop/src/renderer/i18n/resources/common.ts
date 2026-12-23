// Textos comunes (es/en). Mantener ambas ramas con las mismas claves:
// i18n.test.ts lo comprueba para todas las areas.
export const common = {
  es: {
    close: "Cerrar",
    cancel: "Cancelar",
    confirm: "Confirmar",
    more: "Más opciones",
    loading: "Cargando…",
    unavailable: "No disponible",
    unavailableHint: "El runtime todavía no expone estos datos.",
    retry: "Reintentar",
    typeToConfirm: "Escribe «{{text}}» para confirmar",
  },
  en: {
    close: "Close",
    cancel: "Cancel",
    confirm: "Confirm",
    more: "More options",
    loading: "Loading…",
    unavailable: "Not available",
    unavailableHint: "The runtime does not expose this data yet.",
    retry: "Retry",
    typeToConfirm: "Type “{{text}}” to confirm",
  },
} as const;
