// Avisos efimeros (busy, errores de puente, drift de protocolo, cancelacion).
// Cada toast se auto-descarta; tambien se puede cerrar a mano. El temporizador se
// pausa mientras el puntero o el foco de teclado estan sobre el aviso (WCAG 2.2.1).
// Entran subiendo desde abajo y salen fundiendose (design/motion.tsx).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { MotionBox, Presence } from "../design/motion";
import { useNexoStore, type Toast } from "../store";
import { Icon, IconButton } from "../ui";
import type { IconName } from "../ui/iconPaths";
import "./system.css";

export const AUTO_DISMISS_MS = 4500;

const ICONS: Record<Toast["kind"], IconName> = { info: "info", success: "check", warn: "alert", error: "alert" };

export function Toasts() {
  const toasts = useNexoStore((s) => s.toasts);
  // La region viva existe siempre: si se monta junto con su primer aviso, los
  // lectores de pantalla suelen no anunciarlo.
  return (
    <div className="toasts" role="status" aria-live="polite">
      <Presence>
        {toasts.map((t) => (
          <ToastItem key={t.id} toast={t} />
        ))}
      </Presence>
    </div>
  );
}

function ToastItem({ toast }: { toast: Toast }) {
  const { t } = useTranslation("system");
  const dismiss = useNexoStore((s) => s.dismissToast);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const paused = hovered || focused;
  useEffect(() => {
    if (paused) return undefined;
    const id = window.setTimeout(() => dismiss(toast.id), AUTO_DISMISS_MS);
    return () => window.clearTimeout(id);
  }, [toast.id, dismiss, paused]);

  return (
    <MotionBox
      preset="toast"
      className={`toast toast-${toast.kind}`}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false); }}
    >
      <Icon name={ICONS[toast.kind] ?? "info"} className="toast-ic" />
      <span className="toast-text">{toast.text}</span>
      <IconButton icon="x" size="xs" label={t("toastClose")} onPress={() => dismiss(toast.id)} />
    </MotionBox>
  );
}
