// Derivaciones puras para la pantalla de Modelos: agrupan los ModelTarget reales por
// proveedor y calculan su estado. No inventan datos que el runtime no expone.
import type { IconName } from "../ui";
import type { ModelTarget } from "../../shared/protocol";

export type ProviderStatus = "ready" | "partial" | "blocked" | "none";

export interface ProviderGroup {
  readonly provider: string;
  readonly models: readonly ModelTarget[];
  readonly status: ProviderStatus;
  readonly readyCount: number;
  readonly scope: "local" | "cloud" | "mixed" | "unknown";
  /** Motivos de bloqueo reales (sin repetir), en el orden de los modelos. */
  readonly blockers: readonly string[];
  /** Hay algun modelo bloqueado sin `blocker` informado. */
  readonly blockerUnknown: boolean;
}

// Proveedores conocidos en el orden de la direccion visual; se muestran siempre.
export const KNOWN_PROVIDERS = ["ollama", "llamacpp", "openai_compatible", "anthropic"] as const;

const PROVIDER_ICONS: Readonly<Record<string, IconName>> = {
  ollama: "laptop",
  llamacpp: "cpu",
  openai_compatible: "plug",
  anthropic: "cloud",
};

export function providerIcon(provider: string): IconName {
  return PROVIDER_ICONS[provider] ?? "box";
}

export function isKnownProvider(provider: string): boolean {
  return (KNOWN_PROVIDERS as readonly string[]).includes(provider);
}

function scopeOf(models: readonly ModelTarget[]): ProviderGroup["scope"] {
  if (models.length === 0) return "unknown";
  const cloud = models.some((model) => model.scope === "cloud");
  const local = models.some((model) => model.scope === "local");
  if (cloud && local) return "mixed";
  return cloud ? "cloud" : "local";
}

function statusOf(models: readonly ModelTarget[]): ProviderStatus {
  if (models.length === 0) return "none";
  const ready = models.filter((model) => model.ready).length;
  if (ready === models.length) return "ready";
  return ready === 0 ? "blocked" : "partial";
}

export function groupModelsByProvider(models: readonly ModelTarget[]): readonly ProviderGroup[] {
  const byProvider = new Map<string, ModelTarget[]>();
  for (const provider of KNOWN_PROVIDERS) byProvider.set(provider, []);
  for (const model of models) {
    // "auto" es el selector automatico del runtime, no un modelo de un proveedor.
    if (model.target_id === "auto") continue;
    const list = byProvider.get(model.provider) ?? [];
    list.push(model);
    byProvider.set(model.provider, list);
  }
  return Array.from(byProvider, ([provider, list]) => {
    const blocked = list.filter((model) => !model.ready);
    const blockers = [...new Set(blocked.map((model) => model.blocker?.trim()).filter((value): value is string => Boolean(value)))];
    return {
      provider,
      models: list,
      status: statusOf(list),
      readyCount: list.filter((model) => model.ready).length,
      scope: scopeOf(list),
      blockers,
      blockerUnknown: blocked.some((model) => !model.blocker?.trim()),
    };
  });
}

/** Modelos de proveedores (sin el selector `auto`), en el orden informado. */
export function selectableModels(models: readonly ModelTarget[]): readonly ModelTarget[] {
  return models.filter((model) => model.target_id !== "auto");
}

// --- Credenciales ---

export const CREDENTIAL_NAME_PATTERN = /^[A-Z][A-Z0-9_]{2,63}$/u;
export const DEFAULT_CREDENTIAL_NAME = "OPENAI_API_KEY";
export const SUGGESTED_CREDENTIAL_NAMES = [DEFAULT_CREDENTIAL_NAME, "ANTHROPIC_API_KEY"] as const;

export function isValidCredentialName(name: string): boolean {
  return CREDENTIAL_NAME_PATTERN.test(name.trim());
}
