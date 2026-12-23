import { useTranslation } from "react-i18next";

const CODES = ["action_intent_not_persisted", "action_effect_ambiguous"] as const;
export type BlockedHelpCode = (typeof CODES)[number];

/** Codigo de bloqueo de accion conocido; el runtime puede anadir detalle tras «:» (p. ej. `action_effect_ambiguous: write_file a1`). */
export function blockedHelpCode(reason: unknown): BlockedHelpCode | null {
  if (typeof reason !== "string") return null;
  const head = reason.split(":", 1)[0]?.trim();
  return (CODES as readonly string[]).includes(head ?? "") ? (head as BlockedHelpCode) : null;
}

/** Ayuda es/en bajo el codigo tecnico de un job bloqueado: que paso y que hacer (no hay comando /resume: reanudar es POST /missions/<id>/resume). Solo presentacion. */
export function BlockedHelp({ reason }: { readonly reason: unknown }) {
  const { t } = useTranslation("diagnostics");
  const code = blockedHelpCode(reason);
  if (code === null) return null;
  return (
    <p className="meta blocked-help">
      <span>{t(`blocked.${code}`)}</span>{" "}
      <span>{t("blocked.action")}</span>
    </p>
  );
}
