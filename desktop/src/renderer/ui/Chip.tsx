import { forwardRef, type ReactNode } from "react";
import { Button as AriaButton, type ButtonProps as AriaButtonProps } from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export interface ChipProps extends Omit<AriaButtonProps, "className" | "children" | "style"> {
  /** Icono inicial. */
  icon?: IconName;
  /** Anade un chevron final (el chip abre un menu). */
  menu?: boolean;
  /** Sin borde (chip plano). */
  flat?: boolean;
  /** Estado activo/seleccionado (fondo de acento). */
  on?: boolean;
  className?: string;
  /** Texto; se recorta con elipsis si no cabe. */
  children?: ReactNode;
}

export const Chip = forwardRef<HTMLButtonElement, ChipProps>(function Chip(
  { icon, menu, flat, on, className, children, ...rest },
  ref,
) {
  return (
    <AriaButton {...rest} ref={ref} className={cx("chip", flat && "flat", on && "on", className)}>
      {icon ? <Icon name={icon} /> : null}
      <span className="t">{children}</span>
      {menu ? <Icon name="chevD" size="s" /> : null}
    </AriaButton>
  );
});
