// Teclado de un grupo de radios hecho con botones (patron WAI-ARIA radiogroup):
// flechas (izquierda/arriba = anterior, derecha/abajo = siguiente, circular),
// Inicio y Fin. Selecciona y mueve el foco; los botones usan tabindex itinerante
// (solo el seleccionado es tabulable), asi el grupo es una sola parada de Tab.
import type { KeyboardEvent } from "react";

export function nextRadioIndex(key: string, index: number, count: number): number | null {
  if (count <= 0) return null;
  const from = index < 0 ? 0 : index;
  if (key === "ArrowRight" || key === "ArrowDown") return (from + 1) % count;
  if (key === "ArrowLeft" || key === "ArrowUp") return (from - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}

export function radioGroupKeyDown<T>(event: KeyboardEvent<HTMLElement>, values: readonly T[], value: T, onChange: (value: T) => void, isDisabled: (value: T) => boolean = () => false): void {
  const enabled = values.filter((item) => !isDisabled(item));
  const next = nextRadioIndex(event.key, enabled.indexOf(value), enabled.length);
  if (next === null) return;
  event.preventDefault();
  const target = enabled[next];
  onChange(target);
  const radios = event.currentTarget.querySelectorAll<HTMLElement>("[role=radio]");
  radios[values.indexOf(target)]?.focus();
}
