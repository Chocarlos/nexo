import { forwardRef, type ReactNode } from "react";
import { Button as AriaButton, type ButtonProps as AriaButtonProps } from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export type ButtonVariant = "default" | "primary" | "ghost" | "danger";
export type ButtonSize = "md" | "sm";

export interface ButtonProps extends Omit<AriaButtonProps, "className" | "children" | "style"> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Icono inicial (antes del texto). */
  icon?: IconName;
  /** Relleno solido con el color del tono (hoy solo cambia `danger`: boton destructivo rojo). */
  solid?: boolean;
  className?: string;
  children?: ReactNode;
}

// `danger` = texto rojo; con `solid` pasa a .btn.danger.pri (fondo rojo, acciones destructivas confirmadas).
const VARIANT_CLASS: Record<ButtonVariant, string> = {
  default: "",
  primary: "pri",
  ghost: "ghost",
  danger: "danger",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "default", size = "md", icon, solid, className, children, ...rest },
  ref,
) {
  return (
    <AriaButton
      {...rest}
      ref={ref}
      className={cx("btn", VARIANT_CLASS[variant], variant === "danger" && solid && "pri", size === "sm" && "sm", className)}
    >
      {icon ? <Icon name={icon} size={size === "sm" ? "s" : "m"} /> : null}
      {children}
    </AriaButton>
  );
});
