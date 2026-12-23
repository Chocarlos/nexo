import { useId, useState, type ReactNode } from "react";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export interface CollapsibleCardProps {
  /** Id del elemento raiz: permite enlazar o llevar el scroll hasta la tarjeta. */
  id?: string;
  /** Nombre de la tarjeta: es el del boton que la abre y cierra y el del grupo que contiene. */
  title: ReactNode;
  /** Una linea bajo el titulo que sigue visible plegada: lo que hace y como se usa. */
  summary?: ReactNode;
  /** Icono en la ficha de la izquierda. */
  icon?: IconName;
  /** Estado a la derecha del encabezado (normalmente un Pill); se ve tambien plegada. */
  status?: ReactNode;
  /** Abierta al montar (no controlada). Por defecto, plegada. */
  defaultExpanded?: boolean;
  /** Si se da, la tarjeta es controlada: el padre decide si esta abierta. */
  isExpanded?: boolean;
  onExpandedChange?: (expanded: boolean) => void;
  className?: string;
  children: ReactNode;
}

/**
 * Tarjeta de ajustes que se pliega a una sola fila. El encabezado es un unico boton
 * (aria-expanded, Enter/Espacio); el contenido entra con `rise` y el chevron gira, solo
 * con transform y opacidad como el resto del sistema de movimiento. Plegada conserva
 * montados a sus hijos (lo escrito no se pierde): solo se oculta.
 */
export function CollapsibleCard({
  id: rootId, title, summary, icon, status, defaultExpanded = false, isExpanded, onExpandedChange, className, children,
}: CollapsibleCardProps) {
  const id = useId();
  const titleId = `${id}-title`;
  const summaryId = `${id}-summary`;
  const panelId = `${id}-panel`;
  const [own, setOwn] = useState(defaultExpanded);
  const open = isExpanded ?? own;
  const toggle = (): void => {
    const next = !open;
    if (isExpanded === undefined) setOwn(next);
    onExpandedChange?.(next);
  };
  return (
    <div id={rootId} className={cx("card", "ui-cc", className)} data-expanded={open || undefined}>
      <h3 className="ui-cc__heading">
        <button
          type="button"
          className="ui-cc__trigger"
          aria-expanded={open}
          aria-controls={panelId}
          aria-labelledby={titleId}
          aria-describedby={summary ? summaryId : undefined}
          onClick={toggle}
        >
          {icon ? <span className="ui-cc__icon" aria-hidden="true"><Icon name={icon} /></span> : null}
          <span className="ui-cc__text">
            <span className="ui-cc__title" id={titleId}>{title}</span>
            {summary ? <span className="ui-cc__summary" id={summaryId}>{summary}</span> : null}
          </span>
          {status ? <span className="ui-cc__status">{status}</span> : null}
          <Icon name="chevD" size="s" className="ui-cc__chev" />
        </button>
      </h3>
      <div className="ui-cc__panel" id={panelId} role="group" aria-labelledby={titleId} hidden={!open}>
        <div className="ui-cc__body">{children}</div>
      </div>
    </div>
  );
}
