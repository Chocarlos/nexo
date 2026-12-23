import { ToggleButton, ToggleButtonGroup } from "react-aria-components";
import { cx } from "./cx";
import { Icon } from "./Icon";
import type { IconName } from "./iconPaths";

export interface SegmentedOption<K extends string = string> {
  id: K;
  label: string;
  icon?: IconName;
  /** Muestra solo el icono; `label` queda como nombre accesible. */
  iconOnly?: boolean;
}

export interface SegmentedProps<K extends string = string> {
  options: ReadonlyArray<SegmentedOption<K>>;
  value: K;
  onChange: (value: K) => void;
  "aria-label": string;
  isDisabled?: boolean;
  className?: string;
}

/** Grupo segmentado de seleccion unica (nunca queda vacio). */
export function Segmented<K extends string = string>({
  options,
  value,
  onChange,
  isDisabled,
  className,
  ...rest
}: SegmentedProps<K>) {
  return (
    <ToggleButtonGroup
      {...rest}
      className={cx("seg", className)}
      selectionMode="single"
      disallowEmptySelection
      isDisabled={isDisabled}
      selectedKeys={[value]}
      onSelectionChange={(keys) => {
        const [next] = keys;
        if (next !== undefined && next !== value) onChange(next as K);
      }}
    >
      {options.map((option) => (
        <ToggleButton key={option.id} id={option.id} aria-label={option.iconOnly ? option.label : undefined}>
          {option.icon ? <Icon name={option.icon} size="s" /> : null}
          {option.iconOnly ? null : option.label}
        </ToggleButton>
      ))}
    </ToggleButtonGroup>
  );
}
