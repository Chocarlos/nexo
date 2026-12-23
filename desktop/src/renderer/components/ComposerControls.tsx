// Controles de la fila inferior del compositor: menu de adjuntos (+), permisos,
// modo de trabajo y modelo + esfuerzo. Sin estado propio: Composer los alimenta.
import { useTranslation } from "react-i18next";
import { MODEL_BLOCKER_CLOUD_LICENSE, type ModelTarget, type MissionMode } from "../../shared/protocol";
import { Chip, IconButton, MenuButton, MenuItem, MenuSection, MenuSeparator, type IconName, type Key } from "../ui";
import { EFFORT_LEVELS, normalizeEffort } from "./effort";
import type { EffortLevel } from "./experienceTypes";

export type PermissionModeValue = "ask" | "accept_edits" | "automatic";

const PERMISSION_MODES = ["ask", "accept_edits", "automatic"] as const satisfies readonly PermissionModeValue[];
const PERMISSION_ICONS: Readonly<Record<PermissionModeValue, IconName>> = {
  ask: "shield",
  accept_edits: "shieldOk",
  automatic: "alert",
};

// MissionMode del runtime; sin la feature negociada solo esta disponible auto.
const MODES: ReadonlyArray<{ id: string; icon: IconName }> = [
  { id: "auto", icon: "mode" },
  { id: "explore", icon: "search" },
  { id: "plan", icon: "plan" },
  { id: "build", icon: "hammer" },
  { id: "review", icon: "diff" },
  { id: "debug", icon: "activity" },
  { id: "autonomous", icon: "route" },
];
const AVAILABLE_MODE = "auto";

/* ---------- + : adjuntar y anadir ---------- */

export interface AttachMenuProps {
  readonly disabled: boolean;
  readonly attachEnabled: boolean;
  readonly onPick: () => void;
  readonly onPasteImage?: () => void;
  readonly onAddDirectory?: () => void;
}

export function AttachMenu({ disabled, attachEnabled, onPick, onPasteImage, onAddDirectory }: AttachMenuProps) {
  const { t } = useTranslation("conversation");
  return (
    <MenuButton
      aria-label={t("composer.attachMenu")}
      trigger={<IconButton icon="plus" label={t("composer.attachMenu")} tooltip isDisabled={disabled} />}
      placement="top start"
      onAction={(key: Key) => {
        if (key === "attach") onPick();
        else if (key === "paste") onPasteImage?.();
        else if (key === "directory") onAddDirectory?.();
      }}
    >
      <MenuItem
        id="attach"
        icon="clip"
        label={t("composer.attachFiles")}
        description={t("composer.attachFilesHint")}
        shortcut="Ctrl U"
        isDisabled={!attachEnabled}
      />
      {onPasteImage ? (
        <MenuItem
          id="paste"
          icon="copy"
          label={t("composer.pasteImage")}
          description={t("composer.pasteImageHint")}
          isDisabled={!attachEnabled}
        />
      ) : null}
      {onAddDirectory ? (
        <>
          <MenuSeparator />
          <MenuItem
            id="directory"
            icon="folder"
            label={t("composer.addDirectory")}
            description={t("composer.addDirectoryHint")}
          />
        </>
      ) : null}
    </MenuButton>
  );
}

/* ---------- Permisos ---------- */

export interface PermissionChipProps {
  readonly value: PermissionModeValue;
  readonly onChange: (mode: PermissionModeValue) => void;
}

export function PermissionChip({ value, onChange }: PermissionChipProps) {
  const { t } = useTranslation("conversation");
  const current = t(`composer.permission.${value}`);
  return (
    <MenuButton
      aria-label={t("composer.permission.label")}
      trigger={
        <Chip flat menu icon={PERMISSION_ICONS[value]} aria-label={`${t("composer.permission.label")}: ${current}`}>
          {current}
        </Chip>
      }
      placement="top start"
      selectedKey={value}
      onSelectedKeyChange={(key) => onChange(key as PermissionModeValue)}
    >
      {PERMISSION_MODES.map((mode) => (
        <MenuItem
          key={mode}
          id={mode}
          icon={PERMISSION_ICONS[mode]}
          label={t(`composer.permission.${mode}`)}
          description={t(`composer.permission.${mode}Hint`)}
        />
      ))}
    </MenuButton>
  );
}

/* ---------- Modo de trabajo (solo lectura hasta que el runtime lo admita) ---------- */

export function ModeChip({ value, onChange, disabled = false, enforced = false }: { value?: MissionMode; onChange?: (mode: MissionMode | undefined) => void; disabled?: boolean; enforced?: boolean }) {
  const { t } = useTranslation("conversation");
  const selected = value?.toLowerCase() ?? AVAILABLE_MODE;
  const current = t(`composer.mode.${selected}`);
  return (
    <MenuButton
      aria-label={t("composer.mode.label")}
      trigger={
        <Chip flat menu icon="mode" aria-label={`${t("composer.mode.label")}: ${current}`}>
          {current}
        </Chip>
      }
      placement="top start"
    >
      <MenuSection
        title={t("composer.mode.label")}
        note={onChange ? undefined : t("composer.mode.note")}
        selectedKey={selected}
        onSelectedKeyChange={(key) => onChange?.(key === "auto" ? undefined : String(key).toUpperCase() as MissionMode)}
      >
        {MODES.map((mode) => (
          <MenuItem
            key={mode.id}
            id={mode.id}
            icon={mode.icon}
            label={t(`composer.mode.${mode.id}`)}
            description={t(`composer.mode.${mode.id}${enforced && ["explore", "plan", "review"].includes(mode.id) ? "Enforced" : ""}Hint`)}
            isDisabled={disabled || (!onChange && mode.id !== AVAILABLE_MODE)}
          />
        ))}
      </MenuSection>
    </MenuButton>
  );
}

/* ---------- Modelo y esfuerzo ---------- */

const MODEL_PREFIX = "model:";
const EFFORT_PREFIX = "effort:";

export interface ModelEffortChipProps {
  readonly effort: string;
  readonly effortDisabled: boolean;
  readonly onEffortChange: (effort: EffortLevel) => void;
  readonly modelId?: string;
  readonly models: readonly ModelTarget[];
  readonly onModelChange?: (modelId: string) => void;
  /** Cambio de modelo o esfuerzo pedido y aun sin confirmar por el runtime. */
  readonly pending?: boolean;
}

export function ModelEffortChip({
  effort,
  effortDisabled,
  onEffortChange,
  modelId,
  models,
  onModelChange,
  pending = false,
}: ModelEffortChipProps) {
  const { t } = useTranslation("conversation");
  const level = normalizeEffort(effort);
  const effortLabel = t(`composer.effort.${level}`);
  const hasModels = Boolean(modelId && onModelChange);
  const selectable = models.filter((model) => model.target_id !== "auto");
  const modelName = !hasModels
    ? t("composer.effort.section")
    : modelId === "auto"
      ? t("composer.model.auto")
      : (models.find((model) => model.target_id === modelId)?.display_name ?? modelId ?? "");
  return (
    <MenuButton
      aria-label={t("composer.model.section")}
      trigger={
        <Chip
          flat
          menu
          icon="cpu"
          className="cmp-model-chip"
          aria-label={t(pending ? "composer.model.chipLabelPending" : "composer.model.chipLabel", { model: modelName, effort: effortLabel })}
        >
          {/* Solo el nombre se recorta: esfuerzo y «pendiente» quedan siempre a la vista. */}
          <span className="cmp-model-name">{modelName}</span>
          <span className="cmp-dim"> · {effortLabel}</span>
          {pending ? <span className="cmp-pending"> · {t("composer.model.pendingShort")}</span> : null}
        </Chip>
      }
      placement="top end"
    >
      {hasModels ? (
        <MenuSection
          title={t("composer.model.section")}
          selectedKey={`${MODEL_PREFIX}${modelId}`}
          onSelectedKeyChange={(key) => onModelChange?.(String(key).slice(MODEL_PREFIX.length))}
        >
          <MenuItem
            id={`${MODEL_PREFIX}auto`}
            icon="cpu"
            label={t("composer.model.auto")}
            description={t("composer.model.autoHint")}
          />
          {selectable.map((model) => (
            <MenuItem
              key={model.target_id}
              id={`${MODEL_PREFIX}${model.target_id}`}
              icon={model.scope === "cloud" ? "cloud" : "laptop"}
              label={model.display_name}
              description={
                model.ready
                  ? `${model.provider} · ${model.scope === "local" ? t("composer.model.local") : t("composer.model.cloud")}`
                  : (model.blocker === MODEL_BLOCKER_CLOUD_LICENSE ? t("composer.model.licenseBlocked") : (model.blocker || t("composer.model.unavailable")))
              }
              isDisabled={!model.ready}
            />
          ))}
        </MenuSection>
      ) : null}
      {hasModels ? <MenuSeparator /> : null}
      <MenuSection
        title={t("composer.effort.section")}
        note={t("composer.effort.note")}
        selectedKey={`${EFFORT_PREFIX}${level}`}
        onSelectedKeyChange={(key) => onEffortChange(String(key).slice(EFFORT_PREFIX.length) as EffortLevel)}
      >
        {EFFORT_LEVELS.map((item) => (
          <MenuItem
            key={item}
            id={`${EFFORT_PREFIX}${item}`}
            label={t(`composer.effort.${item}`)}
            description={t(`composer.effort.${item}Hint`)}
            isDisabled={effortDisabled}
          />
        ))}
      </MenuSection>
    </MenuButton>
  );
}
