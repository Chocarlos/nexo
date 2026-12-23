import type { ReactNode } from "react";
import { Switch as AriaSwitch, type SwitchProps as AriaSwitchProps } from "react-aria-components";
import { cx } from "./cx";

export interface SwitchProps extends Omit<AriaSwitchProps, "className" | "style" | "children"> {
  /** Texto junto al interruptor. Sin el, pasar `aria-label`. */
  label?: ReactNode;
  className?: string;
}

/** Interruptor con el aspecto `.sw` (el indicador es un span con `data-selected`). */
export function Switch({ label, className, ...rest }: SwitchProps) {
  return (
    <AriaSwitch {...rest} className={cx("ui-switch", className)}>
      {({ isSelected }) => (
        <>
          <span className="sw" data-selected={isSelected ? "" : undefined} aria-hidden="true" />
          {label ? <span className="ui-switch-l">{label}</span> : null}
        </>
      )}
    </AriaSwitch>
  );
}
