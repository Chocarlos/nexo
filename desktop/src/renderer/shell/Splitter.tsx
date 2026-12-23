// Separador accesible entre columnas de la shell (barra lateral | contenido y
// contenido | panel derecho). Patron WAI-ARIA "window splitter": role=separator
// enfocable con valor, minimo y maximo. Puntero (arrastre con captura) y teclado
// (flechas, Mayus para pasos grandes, Inicio/Fin y Enter para restablecer). No ocupa
// espacio en el flex: su zona de agarre se superpone al borde de la columna.
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { selectPanelWidth, selectSidebarWidth, useUiStore, widthContext } from "../uiStore";
import { KEY_STEP, KEY_STEP_LARGE, SIDEBAR_DEFAULT, widthBounds, type SplitterKind } from "./layoutLimits";

const COLUMN_SELECTOR: Record<SplitterKind, string> = { sidebar: ".side", panel: ".pane" };

/** Ancho real de la columna vecina; si aun no esta medible, el valor de respaldo. */
function measureColumn(handle: HTMLElement | null, kind: SplitterKind, fallback: number): number {
  const column = handle?.closest(".splitter-slot")?.parentElement?.querySelector<HTMLElement>(COLUMN_SELECTOR[kind]);
  const width = column?.getBoundingClientRect().width ?? 0;
  return width > 0 ? Math.round(width) : fallback;
}

export function Splitter({ kind }: { kind: SplitterKind }) {
  const { t } = useTranslation("shell");
  const hintId = useId();
  const handleRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const stored = useUiStore((s) => (kind === "sidebar" ? s.sidebarWidth : s.panelWidth));
  const setColumnWidth = useUiStore((s) => s.setColumnWidth);
  const persistLayout = useUiStore((s) => s.persistLayout);
  const viewport = useUiStore((s) => s.viewport);
  // Los limites dependen del resto de columnas: se suscribe a su estado (clave primitiva) para recalcular aria-valuemax.
  useUiStore((s) => `${s.sidebarWidth}|${s.panelWidth}|${s.sidebarVisible}|${s.panelOpen}`);
  const [measured, setMeasured] = useState<number>(kind === "sidebar" ? SIDEBAR_DEFAULT : 0);

  // Sin ajuste guardado el ancho lo decide CSS: se mide para anunciar el valor real.
  useLayoutEffect(() => {
    setMeasured(measureColumn(handleRef.current, kind, kind === "sidebar" ? SIDEBAR_DEFAULT : 0));
  }, [kind, stored, viewport]);

  const bounds = widthBounds(kind, widthContext(useUiStore.getState()));
  const value = Math.min(bounds.max, Math.max(bounds.min, stored ?? measured));
  // La direccion del eje: el panel crece hacia la izquierda; la barra lateral, hacia la derecha.
  const sign = kind === "sidebar" ? 1 : -1;

  const apply = (width: number | null, persist = true) => setColumnWidth(kind, width, persist);
  // Ancho vigente: el elegido (ya recortado a la ventana) o, sin ajuste, el que dibuja CSS.
  const current = () => {
    const state = useUiStore.getState();
    const chosen = kind === "sidebar" ? selectSidebarWidth(state) : selectPanelWidth(state);
    return chosen ?? measureColumn(handleRef.current, kind, value);
  };

  useEffect(() => () => { drag.current = null; }, []);

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (drag.current) return;
    if (event.button !== 0 && event.pointerType === "mouse") return;
    event.preventDefault();
    handleRef.current?.focus();
    drag.current = { pointerId: event.pointerId, startX: event.clientX, startWidth: current() };
    try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* sin captura: el arrastre sigue en el elemento */ }
    setDragging(true);
  };
  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    apply(state.startWidth + sign * (event.clientX - state.startX), false);
  };
  const endDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
    try { event.currentTarget.releasePointerCapture?.(event.pointerId); } catch { /* ya liberada */ }
    persistLayout();
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? KEY_STEP_LARGE : KEY_STEP;
    let next: number | null | undefined;
    if (event.key === "ArrowRight") next = current() + sign * step;
    else if (event.key === "ArrowLeft") next = current() - sign * step;
    else if (event.key === "Home") next = bounds.min;
    else if (event.key === "End") next = bounds.max;
    else if (event.key === "Enter" || event.key === " ") next = null;
    if (next === undefined) return;
    event.preventDefault();
    apply(next);
  };

  const label = t(`splitter.${kind}`);
  return (
    <div className="splitter-slot" data-kind={kind}>
      <div
        ref={handleRef}
        role="separator"
        aria-orientation="vertical"
        aria-label={label}
        aria-valuemin={bounds.min}
        aria-valuemax={bounds.max}
        aria-valuenow={value}
        aria-valuetext={value ? t("splitter.value", { value }) : undefined}
        aria-describedby={hintId}
        tabIndex={0}
        className="splitter"
        data-dragging={dragging ? "true" : undefined}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onLostPointerCapture={endDrag}
        onDoubleClick={() => apply(null)}
        onKeyDown={onKeyDown}
      />
      <span id={hintId} className="sr">{t("splitter.hint")}</span>
    </div>
  );
}
