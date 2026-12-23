import { createContext, useContext, type ReactNode } from "react";
import {
  Tab as AriaTab,
  TabList as AriaTabList,
  TabPanel as AriaTabPanel,
  Tabs as AriaTabs,
  type Key,
  type TabPanelProps as AriaTabPanelProps,
  type TabsProps as AriaTabsProps,
} from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

const IconOnlyContext = createContext(false);

export interface TabsProps extends Omit<AriaTabsProps, "className" | "style" | "children"> {
  className?: string;
  children: ReactNode;
}

export function Tabs({ className, children, ...rest }: TabsProps) {
  return (
    <AriaTabs {...rest} className={cx("ui-tabs", className)}>
      {children}
    </AriaTabs>
  );
}

export interface TabListProps {
  "aria-label": string;
  /** Solo el tab seleccionado muestra su etiqueta (barra superior); el resto queda en icono con aria-label. */
  iconOnlyUnlessSelected?: boolean;
  className?: string;
  children: ReactNode;
}

export function TabList({ iconOnlyUnlessSelected = false, className, children, ...rest }: TabListProps) {
  return (
    <IconOnlyContext.Provider value={iconOnlyUnlessSelected}>
      <AriaTabList {...rest} className={cx("tabs", className)}>
        {children}
      </AriaTabList>
    </IconOnlyContext.Provider>
  );
}

export interface TabProps {
  id: Key;
  label: string;
  icon?: IconName;
  /** Contador al final (.cnt). */
  count?: number;
  isDisabled?: boolean;
  className?: string;
}

export function Tab({ id, label, icon, count, isDisabled, className }: TabProps) {
  const iconOnly = useContext(IconOnlyContext);
  const hasCount = typeof count === "number";
  return (
    <AriaTab
      id={id}
      isDisabled={isDisabled}
      className={cx("tabb", className)}
      aria-label={iconOnly ? (hasCount ? `${label} (${count})` : label) : undefined}
    >
      {({ isSelected }) => (
        <>
          {icon ? <Icon name={icon} /> : null}
          {!iconOnly || isSelected || !icon ? <span>{label}</span> : null}
          {hasCount && (!iconOnly || isSelected) ? <span className="cnt">{count}</span> : null}
        </>
      )}
    </AriaTab>
  );
}

export interface TabPanelProps extends Omit<AriaTabPanelProps, "className" | "style"> {
  className?: string;
}

export function TabPanel({ className, ...rest }: TabPanelProps) {
  return <AriaTabPanel {...rest} className={cx("ui-tabpanel", className)} />;
}
