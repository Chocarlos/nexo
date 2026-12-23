// Riel de secciones (56 px), presente en todas las pantallas. Cada herramienta
// propia de Nexo tiene aqui su boton (decision de Carlos: 100 % Nexo).
import { useTranslation } from "react-i18next";
import { useNexoStore } from "../store";
import { useUiStore, type Route } from "../uiStore";
import type { IconName } from "../ui/iconPaths";
import { Ic } from "./Ic";
import { selectPendingApprovalCount } from "./selectors";

const TOP: Array<{ route: Route; icon: IconName }> = [
  { route: "home", icon: "home" },
  { route: "inbox", icon: "inbox" },
  { route: "review", icon: "branch" },
  { route: "graph", icon: "graph" },
  { route: "memory", icon: "brain" },
  { route: "library", icon: "library" },
  { route: "observability", icon: "activity" },
];

export function Rail() {
  const { t } = useTranslation("shell");
  const route = useUiStore((s) => s.route);
  const navigate = useUiStore((s) => s.navigate);
  const pending = useNexoStore(selectPendingApprovalCount);
  const sidecar = useNexoStore((s) => s.sidecarState);
  const protocolOk = useNexoStore((s) => s.protocolOk);
  const current = route === "conversation" ? "home" : route;
  const healthy = sidecar === "ready" && protocolOk !== false;

  const item = (target: Route, icon: IconName, label: string, extra?: React.ReactNode) => (
    <button
      key={target}
      type="button"
      className="ib"
      aria-label={label}
      title={label}
      aria-current={current === target ? "page" : undefined}
      onClick={() => navigate(target)}
    >
      <Ic name={icon} />
      {extra}
    </button>
  );

  return (
    <nav className="rail" aria-label={t("rail.label")}>
      {TOP.map(({ route: target, icon }) => {
        if (target === "inbox") {
          const label = pending > 0 ? t("rail.inboxCount", { count: pending }) : t("rail.inbox");
          return item(target, icon, label, pending > 0 ? <span className="badge" aria-hidden="true">{pending > 99 ? "99+" : pending}</span> : null);
        }
        return item(target, icon, t(`rail.${target}`));
      })}
      <span className="rail-gap" />
      {item("diagnostics", healthy ? "shieldOk" : "alert", t("rail.diagnostics"), healthy ? null : <span className="rail-alert" aria-hidden="true" />)}
      {item("settings", "sliders", t("rail.settings"))}
      <button
        type="button"
        className="avatar"
        aria-label={t("rail.account")}
        title={t("rail.account")}
        aria-current={current === "account" ? "page" : undefined}
        onClick={() => navigate("account")}
      >
        <Ic name="users" size="s" />
      </button>
    </nav>
  );
}
