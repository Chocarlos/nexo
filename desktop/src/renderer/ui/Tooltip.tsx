import type { ReactNode } from "react";
import { Tooltip as AriaTooltip, TooltipTrigger, type TooltipProps as AriaTooltipProps } from "react-aria-components";
import { Kbd } from "./Kbd";

export interface TooltipProps {
  /** Texto del tooltip. */
  content: ReactNode;
  /** Atajo opcional, p. ej. "Ctrl B"; se muestra como <kbd class="kbd">. */
  shortcut?: string;
  placement?: AriaTooltipProps["placement"];
  /** Retardo de aparicion en ms (500 por defecto). */
  delay?: number;
  /** Elemento disparador: debe ser un componente react-aria enfocable (Button, IconButton...). */
  children: ReactNode;
}

/** Tooltip accesible: aparece al pasar el raton (tras `delay`) o al enfocar con teclado. */
export function Tooltip({ content, shortcut, placement = "bottom", delay = 500, children }: TooltipProps) {
  return (
    <TooltipTrigger delay={delay} closeDelay={0}>
      {children}
      <AriaTooltip className="tip" placement={placement} offset={6}>
        <span>{content}</span>
        {shortcut ? <Kbd>{shortcut}</Kbd> : null}
      </AriaTooltip>
    </TooltipTrigger>
  );
}
