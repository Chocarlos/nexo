import type { ReactNode } from "react";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export type CalloutTone = "neutral" | "accent" | "ok" | "warn" | "bad";

export interface CalloutProps {
  tone?: CalloutTone;
  /** Nombre de un icono del sistema, o un elemento propio (p. ej. `<ActivityMark />` mientras algo trabaja). */
  icon?: IconName | ReactNode;
  title?: ReactNode;
  /** `note` para informacion fija; `status` si cambia al actuar; `alert` solo para avisos urgentes. */
  role?: "note" | "status" | "alert";
  className?: string;
  children: ReactNode;
}

/** Aviso con icono y fondo suave: la misma pieza que las llamadas de Cuenta, para el resto de pantallas. */
export function Callout({ tone = "neutral", icon = "info", title, role = "note", className, children }: CalloutProps) {
  return (
    <div className={cx("ui-callout", tone !== "neutral" && tone, className)} role={role}>
      <span className="ui-callout__icon" aria-hidden="true">{typeof icon === "string" ? <Icon name={icon as IconName} /> : icon}</span>
      <div className="ui-callout__text">
        {title ? <span className="ui-callout__title">{title}</span> : null}
        <span className="ui-callout__body">{children}</span>
      </div>
    </div>
  );
}
