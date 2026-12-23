// Sistema de movimiento del Desktop (ADR-0001: `motion` con tokens y variante reducida).
// Un único sitio para duraciones, curvas y preajustes, con las mismas cifras que --dur-* y
// --ease-* de theme.css. Solo se animan transform y opacidad: nada que recoloque la
// columna del chat ni dependa del layout del streaming.
//
// Dos piezas: lo que ENTRA y SALE (barra lateral, panel derecho, fondos, avisos) usa
// `motion` con <Presence> + <MotionBox>, que mantiene montado el elemento mientras sale.
// Lo que solo ENTRA (pantalla, seccion, pestana, cambio de conversacion) usa las clases
// `enter-screen` / `enter-fade` de motion.css con una `key` nueva: corren en el
// compositor y no dependen de requestAnimationFrame.
//
// «Ajustes › Movimiento» manda: Sistema sigue a prefers-reduced-motion, Completo anima
// siempre y Reducido deja solo fundidos (sin desplazamientos). En los tests unitarios
// (`motionRuntime.enabled = false`, ver testSetup.ts) las primitivas pintan elementos
// planos y el DOM cambia de forma síncrona.
import { createElement, type HTMLAttributes, type ReactNode } from "react";
import { AnimatePresence, LazyMotion, MotionConfig, domAnimation, m, type Transition, type Variants } from "motion/react";
import { useUiStore } from "../uiStore";
import "./motion.css";

export const EASE_OUT = [0.2, 0.8, 0.2, 1] as const;
export const EASE_IN = [0.4, 0, 1, 1] as const;
/** Segundos; equivalen a --dur-1, --dur-2 y --dur-3. */
export const DURATION = { fast: 0.12, base: 0.18, slow: 0.24 } as const;

/** testSetup.ts marca `__nexoNoMotion`; un test concreto puede reactivarlo. */
export const motionRuntime = { enabled: !(globalThis as { __nexoNoMotion?: boolean }).__nexoNoMotion };

const enter = (duration: number): Transition => ({ duration, ease: EASE_OUT });
const leave: Transition = { duration: DURATION.fast, ease: EASE_IN };

/** Preajustes: `hidden` es el estado de entrada y de salida; `shown`, el de reposo. */
export const PRESETS = {
  /** Columna anclada a la izquierda (barra lateral en ventana ancha). */
  dockLeft: { hidden: { opacity: 0, x: -12 }, shown: { opacity: 1, x: 0, transition: enter(DURATION.base) }, exit: { opacity: 0, x: -12, transition: leave } },
  /** Columna anclada a la derecha (panel derecho en ventana ancha). */
  dockRight: { hidden: { opacity: 0, x: 16 }, shown: { opacity: 1, x: 0, transition: enter(DURATION.base) }, exit: { opacity: 0, x: 16, transition: leave } },
  /** Superpuesto que entra desde el borde izquierdo (ventana estrecha). */
  drawerLeft: { hidden: { x: "-104%" }, shown: { x: 0, transition: enter(DURATION.slow) }, exit: { x: "-104%", transition: { duration: DURATION.base, ease: EASE_IN } } },
  /** Superpuesto que entra desde el borde derecho (ventana estrecha). */
  drawerRight: { hidden: { x: "104%" }, shown: { x: 0, transition: enter(DURATION.slow) }, exit: { x: "104%", transition: { duration: DURATION.base, ease: EASE_IN } } },
  /** Fondo de los superpuestos. */
  scrim: { hidden: { opacity: 0 }, shown: { opacity: 1, transition: enter(DURATION.base) }, exit: { opacity: 0, transition: leave } },
  /** Aviso efímero: sube desde abajo y sale fundiéndose hacia la derecha. */
  toast: { hidden: { opacity: 0, y: 10, scale: 0.98 }, shown: { opacity: 1, y: 0, scale: 1, transition: enter(DURATION.slow) }, exit: { opacity: 0, x: 24, transition: leave } },
  /** Banda bajo la barra de título (estado del motor). */
  banner: { hidden: { opacity: 0, y: -8 }, shown: { opacity: 1, y: 0, transition: enter(DURATION.base) }, exit: { opacity: 0, y: -8, transition: leave } },
} satisfies Record<string, Variants>;

export type MotionPreset = keyof typeof PRESETS;

/** Raíz del sistema: carga solo las animaciones DOM (LazyMotion) y aplica la preferencia. */
export function MotionProvider({ children }: { children: ReactNode }) {
  const pref = useUiStore((state) => state.prefs.motion);
  if (!motionRuntime.enabled) return <>{children}</>;
  return (
    <LazyMotion features={domAnimation} strict>
      <MotionConfig reducedMotion={pref === "full" ? "never" : pref === "reduced" ? "always" : "user"}>{children}</MotionConfig>
    </LazyMotion>
  );
}

/** Mantiene montado lo que sale hasta que termina su animación de salida. */
export function Presence({ children, initial = true, mode = "sync" }: { children: ReactNode; initial?: boolean; mode?: "sync" | "wait" | "popLayout" }) {
  if (!motionRuntime.enabled) return <>{children}</>;
  return <AnimatePresence initial={initial} mode={mode}>{children}</AnimatePresence>;
}

type Tag = "div" | "section" | "aside" | "main" | "li";
type BoxProps = { as?: Tag; preset: MotionPreset; children?: ReactNode } & Omit<HTMLAttributes<HTMLElement>, "children" | "onAnimationStart" | "onDragStart" | "onDragEnd" | "onDrag"> & Record<`data-${string}`, string | undefined>;

/** Elemento animado con un preajuste. Sin motion (tests), es el elemento plano. */
export function MotionBox({ as = "div", preset, children, ...rest }: BoxProps) {
  if (!motionRuntime.enabled) return createElement(as, rest, children);
  const Component = m[as];
  return (
    <Component {...(rest as Record<string, unknown>)} variants={PRESETS[preset]} initial="hidden" animate="shown" exit="exit">
      {children}
    </Component>
  );
}
