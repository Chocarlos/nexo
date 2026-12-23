import { forwardRef } from "react";
import { Button as AriaButton, type ButtonProps as AriaButtonProps } from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";
import { Tooltip } from "./Tooltip";

export interface IconButtonProps extends Omit<AriaButtonProps, "className" | "children" | "style" | "aria-label"> {
  icon: IconName;
  /** Nombre accesible (obligatorio: el boton no tiene texto visible). */
  label: string;
  /** `true` muestra `label` como tooltip; un string lo sustituye. Con `shortcut` siempre hay tooltip. */
  tooltip?: boolean | string;
  /** Atajo de teclado mostrado en el tooltip, p. ej. "Ctrl B". */
  shortcut?: string;
  /** Estado conmutado: aria-pressed + clase `on`. Omitir si no es un boton de dos estados. */
  pressed?: boolean;
  /** Contador sobre el icono; se anade al nombre accesible: "Bandeja (3)". 0 u omitido no muestra nada. */
  badge?: number;
  size?: "md" | "xs";
  className?: string;
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { icon, label, tooltip, shortcut, pressed, badge, size = "md", className, ...rest },
  ref,
) {
  const hasBadge = typeof badge === "number" && badge > 0;
  const accessibleName = hasBadge ? `${label} (${badge})` : label;
  const button = (
    <AriaButton
      {...rest}
      ref={ref}
      aria-label={accessibleName}
      aria-pressed={pressed === undefined ? undefined : pressed}
      className={cx("ib", size === "xs" && "xs", pressed && "on", className)}
    >
      <Icon name={icon} size={size === "xs" ? "s" : "m"} />
      {hasBadge ? (
        <span className="badge" aria-hidden="true">
          {badge}
        </span>
      ) : null}
    </AriaButton>
  );
  if (!tooltip && !shortcut) return button;
  return (
    <Tooltip content={typeof tooltip === "string" ? tooltip : label} shortcut={shortcut}>
      {button}
    </Tooltip>
  );
});
