import type { ReactNode } from "react";
import { cx } from "./cx";

export type PillTone = "ok" | "warn" | "bad" | "acc" | "mut";

export interface PillProps {
  tone?: PillTone;
  children: ReactNode;
  className?: string;
}

/** Etiqueta de estado compacta con tono semantico. */
export function Pill({ tone = "mut", children, className }: PillProps) {
  return <span className={cx("pill", tone, className)}>{children}</span>;
}
