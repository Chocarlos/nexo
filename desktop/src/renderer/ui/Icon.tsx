import { ICON_PATHS, type IconName } from "./iconPaths";
import { cx } from "./cx";

export type IconSize = "s" | "m" | "l";

export interface IconProps {
  name: IconName;
  /** s = 13px, m = 16px (por defecto), l = 19px. */
  size?: IconSize;
  /** Si se da, el icono es una imagen con nombre accesible; si no, es decorativo (aria-hidden). */
  label?: string;
  className?: string;
}

export function Icon({ name, size = "m", label, className }: IconProps) {
  const a11y = label ? { role: "img" as const, "aria-label": label } : { "aria-hidden": true as const };
  return (
    <svg className={cx("ic", size !== "m" && size, className)} viewBox="0 0 24 24" {...a11y}>
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}
