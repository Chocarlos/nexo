// Banda de estado del motor bajo la barra de titulo. Aparece cuando el sidecar no esta
// listo o cuando hay drift de protocolo (el main bloquea de verdad; esto es la red de
// seguridad visible del renderer). Entra y sale deslizandose (design/motion.tsx).
import { useTranslation } from "react-i18next";
import { MotionBox, Presence } from "../design/motion";
import { ActivityDots } from "../shell/Ic";
import { useNexoStore } from "../store";
import { Icon } from "../ui";
import "./system.css";

type Tone = "info" | "warn" | "bad";

export function SidecarBanner() {
  const { t } = useTranslation("system");
  const state = useNexoStore((s) => s.sidecarState);
  const reason = useNexoStore((s) => s.sidecarReason);
  const protocolOk = useNexoStore((s) => s.protocolOk);
  const protocolReported = useNexoStore((s) => s.protocolReported);

  const shortReason = reason ? compactReason(reason) : "";
  let banner: { key: string; tone: Tone; text: string; busy: boolean } | null = null;
  if (protocolOk === false) banner = { key: "protocol", tone: "bad", text: t("sidecarIncompatible", { version: protocolReported }), busy: false };
  else if (state === "starting") banner = { key: "starting", tone: "info", text: t("sidecarStarting"), busy: true };
  else if (state === "reconnecting") banner = { key: "reconnecting", tone: "warn", text: shortReason ? t("sidecarReconnectingReason", { reason: shortReason }) : t("sidecarReconnecting"), busy: true };
  else if (state === "down") banner = { key: "down", tone: "bad", text: shortReason ? t("sidecarDownReason", { reason: shortReason }) : t("sidecarDown"), busy: false };

  return (
    <Presence initial={false}>
      {banner ? (
        <MotionBox key={banner.key} preset="banner" className={`banner banner-${banner.tone}`} role={banner.tone === "bad" ? "alert" : "status"}>
          {banner.busy ? <ActivityDots size={16} color="var(--banner-tone)" /> : <Icon name="alert" className="banner-ic" />}
          <span title={reason ?? undefined}>{banner.text}</span>
        </MotionBox>
      ) : null}
    </Presence>
  );
}

function compactReason(value: string): string {
  const normalized = value.replace(/\s+/g, " ").trim();
  return normalized.length > 220 ? `${normalized.slice(0, 220)}…` : normalized;
}
