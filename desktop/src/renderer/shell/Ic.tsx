// Icono del sistema v1 (trazos de ui/iconPaths.ts). Decorativo salvo que reciba label.
import { ICON_PATHS, type IconName } from "../ui/iconPaths";

export function Ic({ name, size, label, className, style }: { name: IconName; size?: "s" | "l"; label?: string; className?: string; style?: React.CSSProperties }) {
  const cls = ["ic", size, className].filter(Boolean).join(" ");
  return (
    <svg className={cls} viewBox="0 0 24 24" style={style} {...(label ? { role: "img", "aria-label": label } : { "aria-hidden": true })}>
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

/** Motivo de marca: dos nodos que se conectan. Indicador de actividad. */
export function ActivityDots({ label, size = 16, color = "var(--acc)" }: { label?: string; size?: number; color?: string }) {
  return (
    <svg className="ic nl" viewBox="0 0 24 24" width={size} height={size} style={{ width: size, height: size, color }} {...(label ? { role: "img", "aria-label": label } : { "aria-hidden": true })}>
      <circle cx="5.5" cy="12" r="2.6" fill="currentColor" stroke="none" />
      <line x1="8" y1="12" x2="16" y2="12" />
      <circle className="n2" cx="18.5" cy="12" r="2.6" fill="currentColor" stroke="none" />
    </svg>
  );
}

/** Logo de Nexo: cuadrado redondeado en Azul Nexo con la N de dos nodos. */
export function NexoLogo({ size = 20, id }: { size?: number; id: string }) {
  const gradient = `nexo-logo-${id}`;
  return (
    <svg width={size} height={size} viewBox="0 0 256 256" aria-hidden="true" style={{ flex: "none" }}>
      <defs>
        <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#448efa" />
          <stop offset="1" stopColor="#226ce8" />
        </linearGradient>
      </defs>
      <rect x="20" y="20" width="216" height="216" rx="52" fill={`url(#${gradient})`} />
      <g fill="none" stroke="#f5f9ff" strokeWidth="16" strokeLinecap="round">
        <line x1="87" y1="189" x2="87" y2="64" />
        <line x1="87" y1="64" x2="169" y2="189" />
        <line x1="169" y1="64" x2="169" y2="189" />
      </g>
      <circle cx="69" cy="64" r="13" fill="#f5f9ff" />
      <circle cx="187" cy="189" r="13" fill="#f5f9ff" />
    </svg>
  );
}
