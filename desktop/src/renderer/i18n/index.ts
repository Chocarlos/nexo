// i18n del renderer (es/en). El idioma sigue al sistema (navigator.language, que
// en Electron refleja app.getLocale()) salvo que el usuario elija otro en Ajustes.
// Cada area aporta su archivo en resources/<area>.ts con { es, en } y la misma
// forma de claves; aqui solo se registran. Nada se descarga en runtime.
import i18next from "i18next";
import { initReactI18next } from "react-i18next";
import { common } from "./resources/common";
import { account } from "./resources/account";
import { system } from "./resources/system";
import { graph } from "./resources/graph";
import { layers } from "./resources/layers";
import { observability } from "./resources/observability";
import { attachments } from "./resources/attachments";
import { execution } from "./resources/execution";
import { missionExtras } from "./resources/missionExtras";
import { diagnostics } from "./resources/diagnostics";
import { memory } from "./resources/memory";
import { library } from "./resources/library";
import { review } from "./resources/review";
import { conversation } from "./resources/conversation";
import { chat } from "./resources/chat";
import { diff } from "./resources/diff";
import { models } from "./resources/models";
import { inbox } from "./resources/inbox";
import { mission } from "./resources/mission";
import { settings } from "./resources/settings";
import { shell } from "./resources/shell";

export type Language = "es" | "en";
export const LANGUAGES: readonly Language[] = ["es", "en"];

const AREAS = { common, shell, conversation, settings, mission, inbox, diff, chat, models, review, library, memory, diagnostics, missionExtras, execution, attachments, observability, layers, graph, system, account } as const;

function bundle(language: Language): Record<string, Record<string, unknown>> {
  return Object.fromEntries(Object.entries(AREAS).map(([area, resources]) => [area, resources[language]]));
}

export function systemLanguage(raw: string | null | undefined): Language {
  return raw?.toLowerCase().startsWith("en") ? "en" : "es";
}

export const i18n = i18next.createInstance();
void i18n.use(initReactI18next).init({
  resources: { es: bundle("es"), en: bundle("en") },
  lng: systemLanguage(globalThis.navigator?.language),
  fallbackLng: "es",
  ns: Object.keys(AREAS),
  defaultNS: "common",
  interpolation: { escapeValue: false },
  returnNull: false,
  initAsync: false,
});

export function setLanguage(language: Language): void {
  void i18n.changeLanguage(language);
  document.documentElement.lang = language;
}
