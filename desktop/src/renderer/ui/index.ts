// Primitivas UI del sistema visual v1 sobre react-aria-components.
// Las pantallas importan desde aqui ("../ui"), nunca react-aria-components directamente.
import "./ui.css";

export { ActivityMark, type ActivityMarkProps } from "./ActivityMark";
export { Button, type ButtonProps, type ButtonSize, type ButtonVariant } from "./Button";
export { Callout, type CalloutProps, type CalloutTone } from "./Callout";
export { Chip, type ChipProps } from "./Chip";
export { CollapsibleCard, type CollapsibleCardProps } from "./CollapsibleCard";
export { ConfirmDialog, Dialog, DialogBody, DialogFooter, type ConfirmDialogProps, type DialogProps } from "./Dialog";
export { Icon, type IconProps, type IconSize } from "./Icon";
export { IconButton, type IconButtonProps } from "./IconButton";
export { ICON_PATHS, type IconName } from "./iconPaths";
export { Kbd, type KbdProps } from "./Kbd";
export {
  Menu,
  MenuButton,
  MenuItem,
  MenuSection,
  MenuSeparator,
  MenuTrigger,
  type Key,
  type MenuButtonProps,
  type MenuItemProps,
  type MenuProps,
  type MenuSectionProps,
} from "./Menu";
export { Pill, type PillProps, type PillTone } from "./Pill";
export { Segmented, type SegmentedOption, type SegmentedProps } from "./Segmented";
export { Switch, type SwitchProps } from "./Switch";
export { Tab, TabList, TabPanel, Tabs, type TabListProps, type TabPanelProps, type TabProps, type TabsProps } from "./Tabs";
export { Tooltip, type TooltipProps } from "./Tooltip";
