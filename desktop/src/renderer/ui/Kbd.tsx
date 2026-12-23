import type { ReactNode } from "react";
import { cx } from "./cx";

export interface KbdProps {
  children: ReactNode;
  className?: string;
}

/** Atajo de teclado, p. ej. `<Kbd>Ctrl B</Kbd>`. */
export function Kbd({ children, className }: KbdProps) {
  return <kbd className={cx("kbd", className)}>{children}</kbd>;
}
