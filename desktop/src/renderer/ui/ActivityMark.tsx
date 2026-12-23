import { cx } from "./cx";

export interface ActivityMarkProps {
  /** Nombre accesible opcional; sin el, el motivo es decorativo. */
  label?: string;
  className?: string;
}

/** Motivo de marca «dos nodos que se conectan» (indicador de actividad, clase .nl). */
export function ActivityMark({ label, className }: ActivityMarkProps) {
  const a11y = label ? { role: "img" as const, "aria-label": label } : { "aria-hidden": true as const };
  return (
    <svg className={cx("ic nl", className)} viewBox="0 0 24 24" {...a11y}>
      <circle cx="5.5" cy="12" r="2.6" fill="currentColor" stroke="none" />
      <line x1="8" y1="12" x2="16" y2="12" />
      <circle className="n2" cx="18.5" cy="12" r="2.6" fill="currentColor" stroke="none" />
    </svg>
  );
}
