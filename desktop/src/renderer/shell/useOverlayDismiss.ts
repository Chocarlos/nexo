// Cierre de los paneles superpuestos (ventanas estrechas): Esc y devolucion del foco.
import { useEffect, useRef } from "react";

const MENU = "[role='menu'], [role='menuitem'], [role='menuitemradio'], [role='menuitemcheckbox']";

/** Un disparador sirve si sigue en el documento y no es un elemento de un menu emergente. */
const usable = (element: Element | null): element is HTMLElement =>
  element instanceof HTMLElement && element !== document.body && element.isConnected && !element.closest(MENU);

/**
 * Mientras hay un panel superpuesto: Esc lo cierra (salvo que la tecla sea de un menu o
 * dialogo abierto) y, al cerrarse, el foco vuelve al elemento que lo tenia al abrirse
 * (el boton que lo abrio).
 *
 * Si el panel se abrio desde un menu (p. ej. «Paneles» en ventana estrecha), al abrirse el
 * foco esta en el elemento del menu, que desaparece al cerrarse este; react-aria devuelve
 * entonces el foco al boton del menu. Mientras el disparador guardado no sirva, el primer
 * elemento que recibe el foco fuera de un menu pasa a ser el disparador.
 */
export function useOverlayDismiss(open: boolean, close: () => void): void {
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const active = document.activeElement;
    trigger.current = active instanceof HTMLElement && active !== document.body ? active : null;
    const onFocusIn = (event: FocusEvent) => {
      if (usable(trigger.current)) return;
      if (usable(event.target as Element | null)) trigger.current = event.target as HTMLElement;
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (event.target instanceof Element && event.target.closest("[role='dialog'], [role='alertdialog'], [role='menu'], [role='listbox']")) return;
      // Con un modal abierto (aprobacion, primer arranque...) Esc es suyo aunque el foco este fuera.
      if (document.querySelector("[aria-modal='true']")) return;
      event.preventDefault();
      close();
    };
    window.addEventListener("keydown", onKey);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("focusin", onFocusIn);
      const element = trigger.current;
      trigger.current = null;
      if (usable(element)) element.focus();
    };
  }, [open, close]);
}
