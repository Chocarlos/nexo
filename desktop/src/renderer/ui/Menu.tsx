import type { ReactElement, ReactNode } from "react";
import {
  Header,
  Keyboard,
  Menu as AriaMenu,
  MenuItem as AriaMenuItem,
  MenuSection as AriaMenuSection,
  MenuTrigger,
  Popover,
  Separator,
  Text,
  type Key,
  type MenuItemProps as AriaMenuItemProps,
  type PopoverProps,
} from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export type { Key };
/** Disparador generico para `Menu` cuando `MenuButton` no encaja (p. ej. un disparador compuesto). */
export { MenuTrigger };

interface SingleSelection {
  /** Activa seleccion unica: el item con esta clave muestra un check. `null` = ninguno seleccionado. */
  selectedKey?: Key | null;
  onSelectedKeyChange?: (key: Key) => void;
}

function singleSelectionProps({ selectedKey, onSelectedKeyChange }: SingleSelection) {
  if (selectedKey === undefined) return {};
  return {
    selectionMode: "single" as const,
    disallowEmptySelection: true,
    selectedKeys: selectedKey === null ? [] : [selectedKey],
    onSelectionChange: (keys: "all" | Set<Key>) => {
      if (keys === "all") return;
      const [next] = keys;
      if (next !== undefined) onSelectedKeyChange?.(next);
    },
  };
}

/* ---------- Item ---------- */

export interface MenuItemProps extends Omit<AriaMenuItemProps, "children" | "className" | "style" | "textValue" | "id"> {
  /** Clave unica dentro del menu (la recibe `onAction` / `onSelectedKeyChange`). */
  id: Key;
  label: string;
  /** Linea secundaria bajo la etiqueta (.mi-d). */
  description?: string;
  /** Atajo de teclado mostrado a la derecha (.mi-k con .kbd), p. ej. "Ctrl Shift N". */
  shortcut?: string;
  icon?: IconName;
  /** Accion destructiva: texto en tono `bad`. */
  danger?: boolean;
}

export function MenuItem({ id, label, description, shortcut, icon, danger, ...rest }: MenuItemProps) {
  return (
    <AriaMenuItem
      {...rest}
      id={id}
      textValue={label}
      className={cx("mi", !icon && "no-ic", danger && "danger")}
    >
      {({ isSelected }) => (
        <>
          {icon ? <Icon name={icon} /> : null}
          <Text slot="label" className="mi-l">
            {label}
          </Text>
          {shortcut || isSelected ? (
            <span className="mi-end">
              {shortcut ? <Keyboard className="kbd mi-k">{shortcut}</Keyboard> : null}
              {isSelected ? <Icon name="check" className="mi-check" /> : null}
            </span>
          ) : null}
          {description ? (
            <Text slot="description" className="mi-d">
              {description}
            </Text>
          ) : null}
        </>
      )}
    </AriaMenuItem>
  );
}

/* ---------- Seccion y separador ---------- */

export interface MenuSectionProps extends SingleSelection {
  /** Cabecera de la seccion (.mhead.lbl). */
  title?: string;
  /** Nota explicativa bajo la cabecera (texto normal, no en mayusculas): avisos como «no disponible todavia». */
  note?: string;
  "aria-label"?: string;
  children: ReactNode;
}

export function MenuSection({ title, note, "aria-label": ariaLabel, children, ...selection }: MenuSectionProps) {
  return (
    <AriaMenuSection {...singleSelectionProps(selection)} aria-label={title || note ? undefined : ariaLabel}>
      {title || note ? (
        <Header className="mhead lbl">
          {title}
          {note ? <span className="mhead-note">{note}</span> : null}
        </Header>
      ) : null}
      {children}
    </AriaMenuSection>
  );
}

export function MenuSeparator() {
  return <Separator className="msep" />;
}

/* ---------- Menu (popover + lista) y MenuButton (disparador + Menu) ---------- */

export interface MenuProps extends SingleSelection {
  children: ReactNode;
  "aria-label"?: string;
  placement?: PopoverProps["placement"];
  /** Se llama con la clave del item activado. */
  onAction?: (key: Key) => void;
}

/** Popover `.pop` con la lista `.menu`. Va como hijo de `MenuTrigger`/`MenuButton`. */
export function Menu({ children, "aria-label": ariaLabel, placement = "bottom start", onAction, ...selection }: MenuProps) {
  return (
    <Popover className="pop" placement={placement} offset={6}>
      <AriaMenu className="menu" aria-label={ariaLabel} onAction={onAction} {...singleSelectionProps(selection)}>
        {children}
      </AriaMenu>
    </Popover>
  );
}

export interface MenuButtonProps extends MenuProps {
  /** Boton que abre el menu: `IconButton`, `Chip` o `Button` (cualquier componente que renderice un Button de react-aria). */
  trigger: ReactElement;
  isOpen?: boolean;
  onOpenChange?: (isOpen: boolean) => void;
}

export function MenuButton({ trigger, isOpen, onOpenChange, children, ...menu }: MenuButtonProps) {
  return (
    <MenuTrigger isOpen={isOpen} onOpenChange={onOpenChange}>
      {trigger}
      <Menu {...menu}>{children}</Menu>
    </MenuTrigger>
  );
}
